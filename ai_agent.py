"""Built-in AI assistant client (any OpenAI-compatible provider) wired directly to local MCP tools."""

from copy import deepcopy
import json
import secrets
import threading
import time
import urllib.error
import urllib.request

from ai_changes import EDIT_TOOLS, READ_TOOLS, PendingChanges, revision
from auth_notify import AuthError
from design_engine import build_design_bom, run_design_audit
from mcp_server import TOOLS as MCP_TOOLS, tool_allowed

AI_PROVIDER_PRESETS = {
    'ollama': {
        'id': 'ollama',
        'label': 'Ollama (локально)',
        'baseUrl': 'http://127.0.0.1:11434/v1',
        'defaultModel': 'qwen2.5:14b',
        'needsKey': False,
    },
    'lmstudio': {
        'id': 'lmstudio',
        'label': 'LM Studio (локально)',
        'baseUrl': 'http://127.0.0.1:1234/v1',
        'defaultModel': 'local-model',
        'needsKey': False,
    },
    'openai': {
        'id': 'openai',
        'label': 'OpenAI',
        'baseUrl': 'https://api.openai.com/v1',
        'defaultModel': 'gpt-4o-mini',
        'needsKey': True,
    },
    'openrouter': {
        'id': 'openrouter',
        'label': 'OpenRouter',
        'baseUrl': 'https://openrouter.ai/api/v1',
        'defaultModel': 'google/gemini-2.5-flash',
        'needsKey': True,
    },
    'deepseek': {
        'id': 'deepseek',
        'label': 'DeepSeek',
        'baseUrl': 'https://api.deepseek.com/v1',
        'defaultModel': 'deepseek-chat',
        'needsKey': True,
    },
    'gemini': {
        'id': 'gemini',
        'label': 'Google Gemini (OpenAI API)',
        'baseUrl': 'https://generativelanguage.googleapis.com/v1beta/openai',
        'defaultModel': 'gemini-2.5-flash',
        'needsKey': True,
    },
    'custom': {
        'id': 'custom',
        'label': 'Свой OpenAI-совместимый API (vLLM / LocalAI / Proxy)',
        'baseUrl': '',
        'defaultModel': '',
        'needsKey': False,
    },
}

DEFAULT_SYSTEM_PROMPT = (
    'Ты — встроенный сетевой инженер-архитектор NetForge Studio. '
    'Отвечай на русском языке, кратко и по делу. '
    'Работай только с выбранной схемой и доступными локальными данными. '
    'Если для ответа нужны неизвестные сведения, уточни их у пользователя. '
    'Изменения общего стенда выполняет пользователь после просмотра предложения.'
)

MAX_TOOL_CALLS_PER_STEP = 8


def _normalize_base_url(url):
    u = (url or '').strip().rstrip('/')
    if not u:
        return ''
    if not u.startswith(('http://', 'https://')):
        raise AuthError('Base URL должен начинаться с http:// или https://')
    return u


class AiAssistant:
    """Provider-agnostic OpenAI-compatible AI client with direct local MCP tool calling."""

    def __init__(self, store, lab):
        self.store = store
        self.lab = lab
        self.lock = threading.Lock()
        self.changes = PendingChanges(lab)
        self.config = self.store.seed('ai_config', self._default_config)

    @staticmethod
    def _default_config():
        return {
            'enabled': True,
            'provider': 'ollama',
            'baseUrl': 'http://127.0.0.1:11434/v1',
            'apiKey': '',
            'model': 'qwen2.5:14b',
            'temperature': 0.2,
            'maxSteps': 6,
            'useMcpTools': True,
            'systemPrompt': DEFAULT_SYSTEM_PROMPT,
        }

    def get_public_config(self):
        with self.lock:
            cfg = dict(self.config)
            has_key = bool(cfg.get('apiKey'))
            cfg['apiKey'] = '********' if has_key else ''
            cfg['hasApiKey'] = has_key
            cfg['presets'] = list(AI_PROVIDER_PRESETS.values())
            return cfg

    def update_config(self, data):
        with self.lock:
            cfg = dict(self.config)
            if 'enabled' in data:
                cfg['enabled'] = bool(data['enabled'])
            if 'provider' in data:
                prov = str(data['provider'] or 'custom').strip()
                if prov not in AI_PROVIDER_PRESETS:
                    raise AuthError('Неизвестный провайдер ИИ')
                cfg['provider'] = prov
            if 'baseUrl' in data:
                cfg['baseUrl'] = _normalize_base_url(data['baseUrl'])
            if 'apiKey' in data and data['apiKey'] not in (None, '********'):
                cfg['apiKey'] = str(data['apiKey'] or '').strip()[:256]
            if 'model' in data:
                cfg['model'] = str(data['model'] or '').strip()[:128]
            if 'temperature' in data:
                try:
                    t = float(data['temperature'])
                except (TypeError, ValueError) as exc:
                    raise AuthError('Температура должна быть числом от 0 до 2') from exc
                if not 0.0 <= t <= 2.0:
                    raise AuthError('Температура должна быть от 0 до 2')
                cfg['temperature'] = round(t, 2)
            if 'maxSteps' in data:
                try:
                    ms = int(data['maxSteps'])
                except (TypeError, ValueError) as exc:
                    raise AuthError('Макс. шагов должно быть от 1 до 12') from exc
                if not 1 <= ms <= 12:
                    raise AuthError('Макс. шагов должно быть от 1 до 12')
                cfg['maxSteps'] = ms
            if 'useMcpTools' in data:
                cfg['useMcpTools'] = bool(data['useMcpTools'])
            if 'systemPrompt' in data:
                sp = str(data['systemPrompt'] or '').strip()[:4000]
                cfg['systemPrompt'] = sp or DEFAULT_SYSTEM_PROMPT
            self.store.set('ai_config', cfg)
            self.config = cfg
        return self.get_public_config()

    def _headers(self, cfg):
        headers = {
            'Content-Type': 'application/json',
            'User-Agent': 'NetForge-Studio/1.0',
        }
        key = (cfg.get('apiKey') or '').strip()
        if key:
            headers['Authorization'] = f'Bearer {key}'
        return headers

    def _http_json(self, url, method='GET', payload=None, cfg=None, timeout=45):
        cfg = cfg or self.config
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
        req = urllib.request.Request(url, data=body, headers=self._headers(cfg), method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except (ValueError, UnicodeError) as exc:
            raise RuntimeError('Провайдер ИИ вернул некорректный JSON') from exc
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode('utf-8', errors='replace')[:400]
            raise RuntimeError(f'AI API HTTP {exc.code}: {detail}') from exc
        except (OSError, TimeoutError, urllib.error.URLError) as exc:
            raise RuntimeError(f'Не удалось подключиться к {url}: {exc}') from exc

    def test_connection(self):
        with self.lock:
            cfg = dict(self.config)
        base = (cfg.get('baseUrl') or '').rstrip('/')
        if not base:
            raise AuthError('Укажите Base URL провайдера ИИ')
        try:
            data = self._http_json(f'{base}/models', method='GET', cfg=cfg, timeout=12)
            raw_models = data.get('data') if isinstance(data, dict) else (data if isinstance(data, list) else [])
            model_ids = sorted({
                str(m.get('id') or m.get('name'))
                for m in (raw_models or [])
                if isinstance(m, dict) and (m.get('id') or m.get('name'))
            })[:60]
            return {'ok': True, 'models': model_ids, 'count': len(model_ids)}
        except Exception as exc:
            return {'ok': False, 'error': str(exc), 'models': []}

    @staticmethod
    def _allowed_tool_names(user_role):
        return {tool['name'] for tool in MCP_TOOLS if tool_allowed(tool['name'], user_role)}

    def _openai_tools_for_role(self, user_role, scope='shared'):
        allowed = self._allowed_tool_names(user_role) & (EDIT_TOOLS | READ_TOOLS)
        if scope == 'personal':
            allowed &= {'lab_design_audit', 'lab_design_bom', 'lab_topology'}
        elif scope == 'real':
            allowed = {name for name in allowed if name.startswith('real_')}
        elif scope == 'shared':
            allowed = {name for name in allowed if not name.startswith('real_')}
        else:
            raise AuthError('Неизвестное рабочее пространство')
        out = []
        for tool in MCP_TOOLS:
            if tool['name'] not in allowed:
                continue
            name = tool['name']
            schema = deepcopy(tool.get('inputSchema') or {'type': 'object', 'properties': {}})
            description = tool.get('description', '')
            if name in ('lab_topology', 'real_network_topology'):
                description = 'Read the current workspace topology from the local snapshot.'
                schema = {'type': 'object', 'properties': {}, 'additionalProperties': False}
            elif name == 'lab_manage_node':
                schema['properties']['action']['enum'].remove('get_script')
            out.append({'type': 'function', 'function': {
                'name': name, 'description': description, 'parameters': schema,
            }})
        return out

    def _workspace_tool(self, name, args, user_role, scope, user_id):
        if scope == 'personal':
            if not user_id:
                raise AuthError('Для личного графа требуется пользователь', 403)
            graph = self.lab.ws.get_user_graph(user_id)
            operations = {'lab_design_audit': run_design_audit, 'lab_design_bom': build_design_bom,
                          'lab_topology': lambda _: self.lab.ws.snapshot_user_graph(user_id)}
            return self.lab.mcp._text_result(operations[name](graph))
        if (scope == 'real') != name.startswith('real_'):
            raise AuthError('Инструмент недоступен в выбранном графе', 403)
        if name == 'lab_topology':
            args = {'include_l3': False}
        if name == 'real_network_topology':
            args = {'refresh': False}
        return self.lab.mcp._call_tool(name, args, user_role=user_role, use_gateway=False)

    def confirm(self, token, user, scope):
        with self.lock:
            if not self.config.get('enabled', True) or not self.config.get('useMcpTools', True):
                raise AuthError('Инструменты ИИ отключены', 403)
        return self.changes.confirm(token, user, scope)

    def chat(self, messages, user_role='viewer', *, scope='shared', user_id=None, request_id=None):
        if not isinstance(messages, list) or not messages:
            raise AuthError('Передайте непустой список сообщений')
        with self.lock:
            cfg = dict(self.config)
        if not cfg.get('enabled', True):
            raise AuthError('Встроенный ИИ-ассистент отключён администратором', 403)
        base = (cfg.get('baseUrl') or '').rstrip('/')
        model = (cfg.get('model') or '').strip()
        if not base or not model:
            raise AuthError('Настройте Base URL и модель ИИ-провайдера')

        conv = [{'role': 'system', 'content': cfg.get('systemPrompt') or DEFAULT_SYSTEM_PROMPT}]
        conv[0]['content'] += f'\nТекущий граф: {scope}. Доступны только перечисленные инструменты этого графа.'
        for m in messages[-20:]:
            if isinstance(m, dict) and m.get('role') in ('user', 'assistant') and isinstance(m.get('content'), str):
                conv.append({'role': m['role'], 'content': m['content'][:8000]})

        use_tools = bool(cfg.get('useMcpTools', True))
        tools = self._openai_tools_for_role(user_role, scope) if use_tools else []
        allowed = {tool['function']['name'] for tool in tools}
        if allowed & EDIT_TOOLS:
            expected_revision = revision(self.lab)
            conv[0]['content'] += ' Изменение проекта требует подтверждения. Предлагай одно изменение за раз.'
        max_steps = int(cfg.get('maxSteps') or 6)
        tool_log = []

        deadline = time.monotonic() + 60
        for _ in range(max_steps):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('Истекло время выполнения запроса ИИ')
            payload = {
                'model': model,
                'messages': conv,
                'temperature': float(cfg.get('temperature', 0.2)),
            }
            if tools:
                payload['tools'] = tools
                payload['tool_choice'] = 'auto'
            resp = self._http_json(f'{base}/chat/completions', method='POST', payload=payload, cfg=cfg, timeout=remaining)
            if time.monotonic() >= deadline:
                raise RuntimeError('Истекло время выполнения запроса ИИ')
            if not isinstance(resp, dict):
                raise RuntimeError('Некорректный ответ провайдера ИИ')
            choices = resp.get('choices') or []
            if not choices:
                raise RuntimeError('Провайдер ИИ вернул пустой ответ (choices=[])')
            if not isinstance(choices, list) or not isinstance(choices[0], dict):
                raise RuntimeError('Некорректный формат ответа провайдера ИИ')
            msg = choices[0].get('message')
            if not isinstance(msg, dict) or not isinstance(msg.get('content') or '', str):
                raise RuntimeError('Провайдер ИИ вернул некорректное сообщение')
            calls = (msg.get('tool_calls') or []) if tools else []
            if not isinstance(calls, list):
                raise RuntimeError('Некорректный список вызовов инструментов ИИ')
            tcalls = calls[:MAX_TOOL_CALLS_PER_STEP]
            if not tcalls:
                return {
                    'reply': msg.get('content') or '',
                    'model': resp.get('model') or model,
                    'toolCalls': tool_log,
                    'usage': resp.get('usage') or {},
                }

            conv.append({
                'role': 'assistant',
                'content': msg.get('content') or '',
                'tool_calls': tcalls,
            })
            for call in tcalls:
                if time.monotonic() >= deadline:
                    raise RuntimeError('Истекло время выполнения запроса ИИ')
                if not isinstance(call, dict) or not isinstance(call.get('function'), dict):
                    raise RuntimeError('Некорректный вызов инструмента ИИ')
                cid = call.get('id') or 'call'
                fn = call['function']
                tname = fn.get('name')
                if not isinstance(tname, str) or not tname:
                    raise RuntimeError('Провайдер ИИ не указал имя инструмента')
                raw_args = fn.get('arguments', '{}')
                try:
                    targs = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except ValueError as exc:
                    raise RuntimeError('Провайдер ИИ вернул некорректные аргументы инструмента') from exc
                if not isinstance(targs, dict):
                    raise RuntimeError('Аргументы инструмента ИИ должны быть объектом')
                if tname in allowed & EDIT_TOOLS and not (tname == 'lab_racks' and targs.get('action') == 'list'):
                    proposal = self.changes.propose(user_id, request_id or secrets.token_hex(16), expected_revision,
                                                    tname, targs)
                    return {'reply': 'Проверьте изменение общего стенда. Оно ещё не применено.',
                            'proposal': proposal, 'model': model, 'toolCalls': tool_log, 'usage': resp.get('usage', {})}
                if tname not in allowed:
                    res_text = json.dumps({'error': f'Инструмент {tname} недоступен для роли {user_role}'}, ensure_ascii=False)
                    tool_log.append({'name': tname, 'args': targs, 'ok': False, 'preview': res_text[:200]})
                else:
                    try:
                        mcp_res = self._workspace_tool(tname, targs, user_role, scope, user_id)
                        parts = [c.get('text', '') for c in (mcp_res.get('content') or []) if isinstance(c, dict)]
                        res_text = '\n'.join(parts) or json.dumps(mcp_res, ensure_ascii=False)
                        if len(res_text) > 12000:
                            res_text = res_text[:12000] + '\n... [truncated]'
                        tool_log.append({'name': tname, 'args': targs, 'ok': not mcp_res.get('isError'), 'preview': res_text[:240]})
                    except Exception as exc:
                        res_text = json.dumps({'error': str(exc)}, ensure_ascii=False)
                        tool_log.append({'name': tname, 'args': targs, 'ok': False, 'preview': res_text[:200]})
                conv.append({'role': 'tool', 'tool_call_id': cid, 'content': res_text})

        return {
            'reply': 'Достигнут лимит шагов вызова инструментов MCP. Попробуйте уточнить запрос.',
            'model': model,
            'toolCalls': tool_log,
            'usage': {},
        }
