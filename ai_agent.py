"""Built-in AI assistant client (any OpenAI-compatible provider) wired directly to local MCP tools."""

import json
import threading
import urllib.error
import urllib.request

from auth_notify import AuthError
from mcp_server import TOOLS as MCP_TOOLS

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
    'У тебя есть инструменты как для виртуального стенда (lab_*), так и для физической Реальной сети '
    '(real_network_topology, real_snmp_inspect, real_routeros_cli, real_discover_network). '
    'Для анализа реальных устройств (MikroTik, Ubiquiti UniFi Wi-Fi, Eltex, TP-Link, серверов) активно используй '
    'real_network_topology и real_snmp_inspect (анализируй sysObjectID, sysDescr, радиомодули UniFi 41112, SSID, '
    'клиентов Wi-Fi, VLAN и загрузку портов). Перед опасными изменениями кратко поясняй план.'
)

READONLY_TOOLS = {
    'lab_topology',
    'lab_design_audit',
    'lab_design_bom',
    'lab_generate_vendor_cli',
    'mikrotik_list_routers',
    'lab_audit',
    'real_network_topology',
    'real_snmp_inspect',
}
MONITOR_TOOLS = {
    'real_network_topology',
    'real_snmp_inspect',
    'real_routeros_cli',
    'real_discover_network',
}
OPERATOR_TOOLS = READONLY_TOOLS | {
    'lab_node_power',
    'lab_pc_command',
    'lab_failover_test',
    'real_routeros_cli',
    'real_discover_network',
}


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
            self.config = cfg
            self.store.set('ai_config', self.config)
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
        if user_role in ('admin', 'engineer'):
            return {t['name'] for t in MCP_TOOLS}
        if user_role == 'operator':
            return OPERATOR_TOOLS
        if user_role == 'monitor':
            return MONITOR_TOOLS
        return READONLY_TOOLS

    def _openai_tools_for_role(self, user_role):
        allowed = self._allowed_tool_names(user_role)
        out = []
        for tool in MCP_TOOLS:
            if tool['name'] not in allowed:
                continue
            out.append({
                'type': 'function',
                'function': {
                    'name': tool['name'],
                    'description': tool.get('description', ''),
                    'parameters': tool.get('inputSchema') or {'type': 'object', 'properties': {}},
                },
            })
        return out

    def chat(self, messages, user_role='viewer'):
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
        for m in messages[-20:]:
            if isinstance(m, dict) and m.get('role') in ('user', 'assistant') and isinstance(m.get('content'), str):
                conv.append({'role': m['role'], 'content': m['content'][:8000]})

        use_tools = bool(cfg.get('useMcpTools', True))
        tools = self._openai_tools_for_role(user_role) if use_tools else []
        allowed = self._allowed_tool_names(user_role)
        max_steps = int(cfg.get('maxSteps') or 6)
        tool_log = []

        for _ in range(max_steps):
            payload = {
                'model': model,
                'messages': conv,
                'temperature': float(cfg.get('temperature', 0.2)),
            }
            if tools:
                payload['tools'] = tools
                payload['tool_choice'] = 'auto'
            resp = self._http_json(f'{base}/chat/completions', method='POST', payload=payload, cfg=cfg, timeout=60)
            choices = resp.get('choices') or []
            if not choices:
                raise RuntimeError('Провайдер ИИ вернул пустой ответ (choices=[])')
            msg = choices[0].get('message') or {}
            tcalls = msg.get('tool_calls') or []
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
            for call in tcalls[:8]:
                cid = call.get('id') or 'call'
                fn = call.get('function') or {}
                tname = fn.get('name') or ''
                raw_args = fn.get('arguments') or '{}'
                try:
                    targs = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                except ValueError:
                    targs = {}
                if tname not in allowed:
                    res_text = json.dumps({'error': f'Инструмент {tname} недоступен для роли {user_role}'}, ensure_ascii=False)
                    tool_log.append({'name': tname, 'args': targs, 'ok': False, 'preview': res_text[:200]})
                else:
                    try:
                        mcp_res = self.lab.mcp._call_tool(tname, targs if isinstance(targs, dict) else {})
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
