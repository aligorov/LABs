"""Built-in MCP (Streamable HTTP + SSE) server exposing the MikroTik Lab and CHR routers."""

import base64
import json
import queue
import re
import secrets
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


from auditor import run_failover_test, run_network_audit
from capsman import apply_wifi_action, get_wifi_state
from design_engine import build_design_bom, generate_node_cli, is_switch, patch_routes, run_design_audit
from lab_store import LabStore, legacy_json
from rsc_adapt import adapt_rsc_for_chr

PROTOCOL_VERSION = '2025-03-26'


def run_password_ssh(command, password, timeout):
    with tempfile.TemporaryFile() as secret:
        secret.write(password.encode('utf-8') + b'\n')
        secret.seek(0)
        fd = secret.fileno()
        return subprocess.run(['/usr/bin/sshpass', '-d', str(fd), *command], pass_fds=(fd,),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)

TOOLS = [
    {
        'name': 'lab_topology',
        'description': 'Get the full MikroTik Lab topology in AI-friendly format: devices, readable port-to-port wiring (e.g. CHR1:ether2 <-> CHR2:ether2), physical L2 segments before VLAN filtering, NAT subnets, external ports, and optional live L3 addresses/routes/neighbors from running CHRs.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'include_l3': {'type': 'boolean', 'default': True, 'description': 'Also query live interfaces, IP addresses, and routes from running CHR routers'},
            },
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_node_power',
        'description': 'Start or stop a MikroTik CHR router or test PC in the lab.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'node': {'type': ['string', 'integer'], 'description': 'Device name (e.g. "CHR1") or numeric slot ID'},
                'action': {'type': 'string', 'enum': ['start', 'stop']},
            },
            'required': ['node', 'action'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_pc_command',
        'description': 'Execute a network diagnostic command on a running test PC (ip, dhcp, ping HOST, traceroute HOST, port HOST PORT, curl URL, help).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'node': {'type': ['string', 'integer'], 'description': 'Test PC name (e.g. "PC1") or numeric slot ID'},
                'command': {'type': 'string', 'description': 'Command to run inside the test PC'},
            },
            'required': ['node', 'command'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_link_state',
        'description': 'Simulate physical cable unplug/reconnect (Link Down/Up) or WAN impairment (delay_ms, jitter_ms, loss_pct) without deleting the link.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'link_id': {'type': 'string', 'description': 'Cable link ID from lab_topology'},
                'disabled': {'type': 'boolean', 'description': 'true to unplug (link down), false to reconnect (link up)'},
                'delay_ms': {'type': 'integer', 'minimum': 0, 'maximum': 5000, 'description': 'Optional one-way latency in milliseconds (0 disables)'},
                'jitter_ms': {'type': 'integer', 'minimum': 0, 'maximum': 2000, 'description': 'Optional jitter +/- milliseconds'},
                'loss_pct': {'type': 'number', 'minimum': 0, 'maximum': 100, 'description': 'Optional packet loss percentage (0-100)'},
            },
            'required': ['link_id'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_audit',
        'description': 'Run a live cross-device operational audit across all MikroTik routers: VLAN trunk mismatches across cables, Bonding/LACP health, VRRP Master/Backup/Split-Brain status, and OSPF/BGP neighbor states.',
        'inputSchema': {
            'type': 'object',
            'properties': {},
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_failover_test',
        'description': 'Run an automated end-to-end ping test from a running test PC (optionally pulsing a redundant link down briefly to prove VRRP/BGP/LACP failover and auto-restoring it).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'pc': {'type': ['string', 'integer'], 'description': 'Optional test PC name or slot ID (defaults to first running PC)'},
                'target': {'type': 'string', 'default': '8.8.8.8', 'description': 'Target IPv4/host to ping'},
                'link_id': {'type': 'string', 'description': 'Optional cable ID to temporarily disable and restore for failover verification'},
            },
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_export_for_hardware',
        'description': 'Export a running lab router config adapted for real physical MikroTik hardware (.rsc): removes lab management interfaces/ACLs, restores hw=yes on bridge ports, and lints CRS3xx/CRS5xx hardware offload & LACP caveats.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'router': {'type': ['string', 'integer'], 'description': 'Router name (e.g. "CORE1") or numeric slot ID'},
            },
            'required': ['router'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_import_from_hardware',
        'description': 'Adapt a real physical MikroTik .rsc configuration for a lab CHR node (preserving model port names, stripping switch ASIC ACLs/breakout sub-channels/l2mtu, adapting bond-core for CHR) and optionally save it as the node startup script.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'router': {'type': ['string', 'integer'], 'description': 'Target lab router name or slot ID'},
                'rsc': {'type': 'string', 'description': 'Raw RouterOS .rsc configuration exported from physical hardware'},
                'apply_to_startup': {'type': 'boolean', 'default': True, 'description': 'Save adapted .rsc into the node startup script'},
            },
            'required': ['router', 'rsc'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_capsman_manage',
        'description': 'Manage MikroTik RouterOS v7 Wi-Fi & CAPsMAN (/interface/wifi/*) on a running router, or deploy official Enterprise Wi-Fi CAPsMAN preset.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'router': {'type': ['string', 'integer'], 'description': 'Router name or slot ID'},
                'action': {'type': 'string', 'enum': ['get', 'set_capsman', 'set_cap', 'add_security', 'add_channel', 'add_datapath', 'add_configuration', 'add_provisioning', 'remove_item', 'preset_enterprise_wifi']},
                'params': {'type': 'object', 'description': 'Optional RouterOS attributes matching official /interface/wifi docs'},
            },
            'required': ['router', 'action'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_design_audit',
        'description': 'Run static CAD/DRC audit over the topology: checks physical port compatibility (SFP+/RJ45/QSFP), speed bottlenecks, PoE switch budgets, rack unit collisions/capacity, UPS load, and VLAN symmetry.',
        'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
    },
    {
        'name': 'lab_design_bom',
        'description': 'Generate Bill of Materials (equipment counts, SFP/DAC transceivers, patch cords), cable schedule, and IP/VLAN plan from the current topology.',
        'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
    },
    {
        'name': 'lab_generate_vendor_cli',
        'description': 'Generate starter CLI config or port matrix for a node (Eltex MES/ESR, TP-Link JetStream, Ubiquiti UniFi, MikroTik RouterOS) from its portPlan, VLANs, and connected neighbors.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'node': {'type': ['string', 'integer'], 'description': 'Node name or numeric slot ID'},
            },
            'required': ['node'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'mikrotik_list_routers',
        'description': 'List MikroTik CHR routers in the lab with their running state, firmware image, and management ports (HTTP, HTTPS, WinBox, SSH, API, API-SSL).',
        'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
    },
    {
        'name': 'mikrotik_rest_request',
        'description': 'Send an HTTP request to a running CHR router /rest API (RouterOS 7.1+). Example paths: "ip/address", "ip/route", "interface", "system/resource", "ip/firewall/filter/print".',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'router': {'type': ['string', 'integer'], 'description': 'CHR router name (e.g. "CHR1") or slot ID'},
                'method': {'type': 'string', 'enum': ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']},
                'path': {'type': 'string', 'description': 'Path under /rest, e.g. "ip/address"'},
                'query': {'type': 'object', 'description': 'Optional URL query parameters for GET'},
                'body': {'type': 'object', 'description': 'Optional JSON body for POST/PUT/PATCH'},
            },
            'required': ['router', 'method', 'path'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'mikrotik_execute_cli',
        'description': 'Execute a RouterOS CLI command on a running CHR router over internal SSH (works on both RouterOS v6 and v7).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'router': {'type': ['string', 'integer'], 'description': 'CHR router name (e.g. "CHR1") or slot ID'},
                'command': {'type': 'string', 'description': 'RouterOS CLI command, e.g. "/ip/address/print"'},
            },
            'required': ['router', 'command'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'mikrotik_export_config',
        'description': 'Export RouterOS configuration (/export) from a running CHR router.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'router': {'type': ['string', 'integer'], 'description': 'CHR router name or slot ID'},
                'section': {'type': 'string', 'description': 'Optional menu prefix, e.g. "/ip/firewall"'},
                'show_sensitive': {'type': 'boolean', 'default': False},
            },
            'required': ['router'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'mikrotik_get_interfaces',
        'description': 'Get interfaces, IPv4 addresses, and IPv4 routes from a running CHR router.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'router': {'type': ['string', 'integer'], 'description': 'CHR router name or slot ID'},
            },
            'required': ['router'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'mikrotik_get_logs',
        'description': 'Fetch recent log entries from a running CHR router.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'router': {'type': ['string', 'integer'], 'description': 'CHR router name or slot ID'},
                'limit': {'type': 'integer', 'default': 50, 'minimum': 1, 'maximum': 500},
                'topics': {'type': 'string', 'description': 'Optional substring filter for topics'},
            },
            'required': ['router'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'real_network_topology',
        'description': 'Get the physical production Real Network topology graph, models, port links, and live telemetry (SNMP/API/Wi-Fi clients/SSIDs/VLANs/traffic).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'refresh': {'type': 'boolean', 'default': False, 'description': 'Poll all real devices before returning'},
            },
            'additionalProperties': False,
        },
    },
    {
        'name': 'real_snmp_inspect',
        'description': 'Perform deep SNMP v2c inspection (system MIB, Enterprise OID, Ubiquiti UniFi Wi-Fi radios/SSIDs/clients, VLANs, interfaces, LLDP, or custom OID walk) on a real device.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'slot': {'type': 'integer', 'description': 'Device ID (slot) in Real Network'},
                'host': {'type': 'string', 'description': 'Target IP/hostname if not querying by slot'},
                'community': {'type': 'string', 'description': 'Optional SNMP community (defaults to saved or public)'},
                'oid': {'type': 'string', 'description': 'Optional custom OID subtree to walk (e.g. 1.3.6.1.4.1.41112)'},
            },
            'additionalProperties': False,
        },
    },
    {
        'name': 'real_routeros_cli',
        'description': 'Execute a RouterOS CLI / API diagnostic command (e.g. /ip/neighbor/print, /interface/vlan/print) on a physical MikroTik in Real Network.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'slot': {'type': 'integer', 'description': 'Real Network MikroTik device slot ID'},
                'command': {'type': 'string', 'description': 'RouterOS command path, e.g. /ip/neighbor/print'},
            },
            'required': ['slot', 'command'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'real_discover_network',
        'description': 'Run smart L2/L3 + SNMP discovery on Real Network (LLDP/MNDP, Bridge FDB, ARP, SNMP v2c, management ports) to identify device vendors, Wi-Fi APs, models, and physical port uplinks.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'cidrs': {'type': 'string', 'description': 'Optional comma-separated subnets to scan'},
                'infra_only': {'type': 'boolean', 'default': True},
            },
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_manage_node',
        'description': 'Create, update, move, delete any node in the NetForge Studio project, or manage its VLANs, portPlan, CAD metadata (mgmtIp, mgmtVlan, rackUnit), and startup .rsc script so the browser UI updates immediately.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['add', 'update', 'delete', 'get_script', 'set_script']},
                'node': {'type': ['string', 'integer'], 'description': 'Target node name or slot ID (required except for add)'},
                'data': {'type': 'object', 'description': 'Fields: name, kind, model, ports, comment, x, y, mgmtIp, mgmtVlan, vlans ([{id,name,comment,subnet}]), portPlan, patchPairs, groupId, script. Use lab_racks for physical placement.'},
            },
            'required': ['action'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_manage_link',
        'description': 'Create, update (vlans, label, lag, media, speedMbps, lengthM, disabled), or delete cables in the NetForge Studio project.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['add', 'update', 'delete']},
                'link_id': {'type': 'string', 'description': 'Cable ID for update/delete'},
                'a': {'type': 'object', 'description': 'Endpoint A for add: {node: name_or_id, port: port_num_or_name}'},
                'b': {'type': 'object', 'description': 'Endpoint B for add: {node: name_or_id, port: port_num_or_name}'},
                'data': {'type': 'object', 'description': 'Link metadata: vlans, label, lag, media, speedMbps, lengthM, disabled'},
            },
            'required': ['action'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_manage_groups_notes',
        'description': 'Create, update, or delete submap groups/racks and sticky notes on the topology canvas.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['add_group', 'update_group', 'delete_group', 'add_note', 'update_note', 'delete_note']},
                'id': {'type': 'string', 'description': 'Group ID or Note ID for update/delete'},
                'data': {'type': 'object', 'description': 'Group/note fields (name, comment, x, y, rackUnits, expanded, nodeIds, text, color)'},
            },
            'required': ['action'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_racks',
        'description': 'List or edit shared racks. Mount moves a device, with automatic placement when rackUnit is omitted. Use rackHeight for desktop devices. Unmount keeps the device.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['list', 'create', 'update', 'delete', 'mount', 'unmount']},
                'rackId': {'type': 'string'},
                'groupId': {'type': 'string', 'description': 'Existing submap to convert on create'},
                'nodeId': {'type': 'integer'},
                'name': {'type': 'string'},
                'location': {'type': 'string'},
                'comment': {'type': 'string'},
                'rackUnits': {'type': 'integer', 'minimum': 1, 'maximum': 60},
                'rackUnit': {'type': ['integer', 'null']},
                'rackHeight': {'type': ['integer', 'null']},
                'depthMm': {'type': ['integer', 'null']},
                'powerBudgetW': {'type': ['number', 'null']},
                'x': {'type': 'integer'},
                'y': {'type': 'integer'},
            },
            'required': ['action'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_sync_from_router',
        'description': 'Merge VLANs, comments and subnets from CHR routers or their saved startup scripts. Missing entries and fields are preserved by default.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'router': {'type': ['string', 'integer'], 'description': 'Optional router name or slot ID; omit to sync all CHR routers'},
                'replace_vlans': {'type': 'boolean', 'default': False, 'description': 'Remove missing VLANs only with a nonempty live result'},
                'sync_script': {'type': 'boolean', 'default': False, 'description': 'Also export running /export config into node startup script'},
            },
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_set_ui_mode',
        'description': 'Switch NetForge Studio UI mode between "lab" (Emulation) and "design" (CAD/Blueprint).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'ui_mode': {'type': 'string', 'enum': ['lab', 'design']},
            },
            'required': ['ui_mode'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'lab_configurations',
        'description': 'List, save, or load saved project snapshots in the NetForge Studio catalog.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['list', 'save', 'load']},
                'name': {'type': 'string', 'description': 'Snapshot name for save'},
                'folder': {'type': 'string', 'default': ''},
                'id': {'type': 'string', 'description': 'Snapshot ID for load'},
                'allowLegacy': {'type': 'boolean', 'description': 'Confirm incomplete v1 archive after separate backup'},
            },
            'required': ['action'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'real_manage_topology',
        'description': 'Create, update, or delete nodes, links, access profiles, and alert rules in the Monitoring (Real Network) workspace.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['add_node', 'update_node', 'delete_node', 'add_link', 'update_link', 'delete_link']},
                'slot': {'type': 'integer', 'description': 'Node slot ID in Monitoring'},
                'link_id': {'type': 'string', 'description': 'Link ID in Monitoring'},
                'data': {'type': 'object'},
            },
            'required': ['action'],
            'additionalProperties': False,
        },
    },
]

LOCAL_TOOLS = {tool['name']: tool for tool in TOOLS}
PRIVILEGED_TOOL_ROLES = frozenset({None, 'admin', 'engineer'})
VIEWER_TOOLS = frozenset({
    'lab_topology',
    'lab_design_audit',
    'lab_design_bom',
    'lab_generate_vendor_cli',
    'mikrotik_list_routers',
    'lab_audit',
    'real_network_topology',
})
MONITOR_TOOLS = frozenset({
    'real_network_topology',
    'real_snmp_inspect',
    'real_routeros_cli',
    'real_discover_network',
})
OPERATOR_TOOLS = VIEWER_TOOLS | MONITOR_TOOLS | {
    'lab_node_power',
    'lab_pc_command',
    'lab_failover_test',
}
ROLE_TOOLS = {'viewer': VIEWER_TOOLS, 'monitor': MONITOR_TOOLS, 'operator': OPERATOR_TOOLS}


def tool_allowed(name, user_role):
    if user_role in PRIVILEGED_TOOL_ROLES:
        return True
    return name in ROLE_TOOLS.get(user_role, ())


class McpError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class McpServer:
    def __init__(self, lab):
        self.lab = lab
        self.store = lab.store if hasattr(lab, 'store') else LabStore(lab.state)
        self.lock = threading.Lock()
        self.sessions = {}
        self.store.seed('mcp', self._initial_config)
        with self.store.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            cfg = self.store.read(db, 'mcp')
            if not cfg.get('token_admin_only'):
                # Older panels returned the server token to all signed-in users.
                if self.store.read(db, 'auth_users', []):
                    cfg['token'] = secrets.token_urlsafe(24)
                cfg['token_admin_only'] = True
                self.store.write(db, 'mcp', cfg)

    def _initial_config(self):
        try:
            cfg = legacy_json(self.lab.state / 'mcp_config.json', {})
        except ValueError:
            cfg = {}
        if isinstance(cfg, dict) and isinstance(cfg.get('token'), str) and len(cfg['token']) >= 16:
            return {'enabled': cfg.get('enabled', True), 'require_auth': cfg.get('require_auth', True),
                    'token': cfg['token']}
        return {'enabled': True, 'require_auth': True, 'token': secrets.token_urlsafe(24)}

    def get_config(self):
        return self.store.get('mcp')

    def update_config(self, enabled=None, require_auth=None):
        with self.lock:
            cfg = self.get_config()
            if enabled is not None:
                if type(enabled) is not bool:
                    raise ValueError('enabled must be boolean')
                cfg['enabled'] = enabled
            if require_auth is not None:
                if type(require_auth) is not bool:
                    raise ValueError('require_auth must be boolean')
                cfg['require_auth'] = require_auth
            self.store.set('mcp', cfg)
            return cfg

    def regenerate_token(self):
        with self.lock:
            cfg = self.get_config()
            cfg['token'] = secrets.token_urlsafe(24)
            self.store.set('mcp', cfg)
            return cfg

    def open_sse_session(self, *, owner=None):
        session_id = secrets.token_hex(16)
        q = queue.Queue(maxsize=128)
        with self.lock:
            self.sessions[session_id] = (owner, q)
        return session_id, q

    def close_sse_session(self, session_id):
        with self.lock:
            self.sessions.pop(session_id, None)

    def post_sse_message(self, session_id, payload, *, owner=None, user_role=None):
        with self.lock:
            session = self.sessions.get(session_id)
        if session is None or session[0] != owner:
            return None
        q = session[1]
        response = self.handle_rpc(payload, user_role=user_role)
        if response is not None:
            try:
                q.put_nowait(response)
            except queue.Full:
                return False
        return True

    def _gateway_tools(self):
        gateway = getattr(self.lab, 'gateway', None)
        if not gateway or not gateway.ready:
            return {}
        tools = {}
        for tool in gateway.list_tools():
            if not isinstance(tool, dict):
                continue
            name = tool.get('name')
            schema = tool.get('inputSchema')
            if (isinstance(name, str) and name.startswith('mikrotik_') and name != 'mikrotik_list_routers'
                    and isinstance(schema, dict) and schema.get('type') == 'object'):
                tools.setdefault(name, tool)
        return tools

    def handle_rpc(self, payload, *, user_role=None):
        if isinstance(payload, list):
            if not payload:
                return self._error(None, -32600, 'Empty batch')
            replies = [res for item in payload if (res := self._handle_single(item, user_role)) is not None]
            return replies or None
        if not isinstance(payload, dict):
            return self._error(None, -32600, 'Invalid JSON-RPC request')
        return self._handle_single(payload, user_role)

    def _handle_single(self, req, user_role):
        if not isinstance(req, dict) or req.get('jsonrpc') != '2.0':
            return self._error(req.get('id') if isinstance(req, dict) else None, -32600, 'Invalid JSON-RPC 2.0 request')
        req_id = req.get('id')
        method = req.get('method')
        params = req.get('params') or {}
        if not isinstance(method, str):
            return self._error(req_id, -32600, 'Missing method')
        if method.startswith('notifications/'):
            return None
        try:
            if method == 'initialize':
                result = {
                    'protocolVersion': PROTOCOL_VERSION,
                    'capabilities': {'tools': {'listChanged': False}},
                    'serverInfo': {'name': 'mikrotik-lab-mcp', 'version': '1.0.0'},
                }
            elif method == 'ping':
                result = {}
            elif method == 'tools/list':
                combined = {name: tool for name, tool in LOCAL_TOOLS.items() if tool_allowed(name, user_role)}
                if user_role in PRIVILEGED_TOOL_ROLES:
                    combined.update(self._gateway_tools())
                result = {'tools': list(combined.values())}
            elif method == 'tools/call':
                name = params.get('name')
                arguments = params.get('arguments') or {}
                if not isinstance(name, str) or not isinstance(arguments, dict):
                    raise McpError(-32602, 'Invalid tools/call parameters')
                result = self._call_tool(name, arguments, user_role=user_role)
            else:
                raise McpError(-32601, f'Method not found: {method}')
            return {'jsonrpc': '2.0', 'id': req_id, 'result': result} if req_id is not None else None
        except McpError as exc:
            return self._error(req_id, exc.code, exc.message) if req_id is not None else None
        except Exception as exc:
            return self._error(req_id, -32603, str(exc)) if req_id is not None else None

    @staticmethod
    def _error(req_id, code, message):
        return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': code, 'message': message}}

    @staticmethod
    def _text_result(data, is_error=False):
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
        return {'content': [{'type': 'text', 'text': text}], 'isError': is_error}

    def _build_topology(self, include_l3=True):
        snapshot = self.lab.snapshot(include_scripts=False)
        nodes = snapshot['nodes']
        links = snapshot['links']
        groups = snapshot.get('groups', [])
        group_by_id = {g['id']: g for g in groups}
        by_id = {n['id']: n for n in nodes}

        def port_label(node, port):
            if node and isinstance(node.get('portNames'), dict):
                return node['portNames'].get(str(port), f'ether{port}')
            return f'ether{port}'

        def ep_label(ep):
            node = by_id.get(ep[0])
            pname = port_label(node, ep[1])
            return f'{node["name"]}:{pname}' if node else f'node{ep[0]}:{pname}'

        connections = []
        wiring = {n['id']: {} for n in nodes}
        components = {}

        def join(first, second):
            merged = components.get(first, {first}) | components.get(second, {second})
            for member in merged:
                components[member] = merged

        for link in links:
            a, b = tuple(link['a']), tuple(link['b'])
            if not link.get('disabled'):
                join(a, b)
            up = link.get('linkUp', False)
            conn = {
                'id': link['id'],
                'from': ep_label(a),
                'to': ep_label(b),
                'link_up': up,
                'disabled': bool(link.get('disabled')),
            }
            if link.get('delayMs'):
                conn['delayMs'] = link['delayMs']
            if link.get('jitterMs'):
                conn['jitterMs'] = link['jitterMs']
            if link.get('lossPct'):
                conn['lossPct'] = link['lossPct']
            connections.append(conn)
            if a[0] in wiring:
                wiring[a[0]][port_label(by_id.get(a[0]), a[1])] = ep_label(b)
            if b[0] in wiring:
                wiring[b[0]][port_label(by_id.get(b[0]), b[1])] = ep_label(a)

        switches = {n['id'] for n in nodes if is_switch(n)}
        routes = patch_routes(nodes)
        for a, b in routes.items():
            if a < b:
                join(a, b)
        for n in nodes:
            if n['id'] in switches and len(n['ports']) > 1:
                first = (n['id'], n['ports'][0])
                for p in n['ports'][1:]:
                    join(first, (n['id'], p))

        seen_domains = set()
        l2_domains = []
        for ep, members in components.items():
            if ep[0] in switches or ep in routes:
                continue
            endpoints = frozenset(m for m in members if m[0] not in switches and m not in routes)
            if not endpoints or endpoints in seen_domains:
                continue
            seen_domains.add(endpoints)
            domain_info = {'endpoints': sorted(ep_label(m) for m in endpoints), 'vlanFilteringApplied': False}
            nat_nodes = [by_id[m[0]] for m in endpoints if by_id.get(m[0], {}).get('kind') == 'nat']
            if nat_nodes:
                domain_info['nat'] = [{'name': nat['name'], 'subnet': nat.get('subnet'), 'gateway': nat.get('gateway')} for nat in nat_nodes]
            l2_domains.append(domain_info)

        l3 = {}
        if include_l3:
            for n in nodes:
                if n['status'] != 'running':
                    continue
                kind = n.get('kind', 'router')
                if kind == 'router':
                    try:
                        creds = self.lab.credentials(n['id'])
                        addrs = self._rest_call(n['id'], creds['username'], creds['password'], 'GET', 'ip/address')
                        routes = self._rest_call(n['id'], creds['username'], creds['password'], 'GET', 'ip/route')
                        neighbors = self._rest_call(n['id'], creds['username'], creds['password'], 'GET', 'ip/neighbor')
                        l3[n['name']] = {
                            'addresses': [{'interface': a.get('interface'), 'address': a.get('address'), 'disabled': a.get('disabled')}
                                          for a in (addrs if isinstance(addrs, list) else [])],
                            'routes': [{'dst': r.get('dst-address'), 'gateway': r.get('gateway'), 'active': r.get('active')}
                                       for r in (routes if isinstance(routes, list) else [])],
                            'neighbors': [{'interface': nb.get('interface'), 'identity': nb.get('identity'), 'address': nb.get('address'), 'platform': nb.get('platform')}
                                          for nb in (neighbors if isinstance(neighbors, list) else [])],
                        }
                    except Exception as exc:
                        l3[n['name']] = {'error': str(exc)}
                elif kind == 'pc':
                    try:
                        l3[n['name']] = {'ip': self.lab.pc_command(n['id'], 'ip')['output'].strip()}
                    except Exception as exc:
                        l3[n['name']] = {'error': str(exc)}

        summary_lines = []
        for n in nodes:
            kind = n.get('kind', 'router')
            kind_label = n.get('model') or kind if kind == 'router' else kind
            w = ', '.join(f'{p}->{peer}' for p, peer in sorted(wiring[n['id']].items())) or 'no cables'
            grp_tag = f' @{group_by_id[n["groupId"]]["name"]}' if n.get('groupId') in group_by_id else ''
            extra = f' [{n.get("image") or n.get("effectiveImage")}]' if kind == 'router' else (
                f' [DHCP {n.get("subnet")}, gw {n.get("gateway")}]' if kind == 'nat' else '')
            summary_lines.append(f'{n["name"]} ({kind_label}, {n["status"]}{grp_tag}{extra}): {w}')

        enriched_nodes = [
            {
                **n,
                **({'groupName': group_by_id[n['groupId']]['name']} if n.get('groupId') in group_by_id else {}),
                'connections': wiring[n['id']],
            }
            for n in nodes
        ]
        enriched_groups = [
            {
                **g,
                'nodes': [n['name'] for n in nodes if n.get('groupId') == g['id']],
            }
            for g in groups
        ]
        result = {
            'summary': summary_lines,
            'groups': enriched_groups,
            'connections': connections,
            'l2_domains': l2_domains,
            'nodes': enriched_nodes,
            'links': links,
        }
        if snapshot.get('linkStats'):
            result['link_stats'] = snapshot['linkStats']
        if include_l3:
            result['l3'] = l3
        return result

    def _resolve_node(self, identifier, expected_kind=None):
        snapshot = self.lab.snapshot()
        nodes = snapshot['nodes']
        matched = None
        if isinstance(identifier, int) or (isinstance(identifier, str) and identifier.isdigit()):
            slot = int(identifier)
            matched = next((n for n in nodes if n['id'] == slot), None)
        elif isinstance(identifier, str):
            lower = identifier.strip().lower()
            matched = next((n for n in nodes if n['name'].lower() == lower), None)
        if not matched:
            raise McpError(-32602, f'Device not found: {identifier}')
        if expected_kind and matched.get('kind', 'router') != expected_kind:
            raise McpError(-32602, f'Device {matched["name"]} is {matched.get("kind", "router")}, expected {expected_kind}')
        return matched

    @staticmethod
    def _resolve_port_num(node, port_ref):
        if isinstance(port_ref, int):
            return port_ref
        s = str(port_ref or '').strip()
        if s.isdigit():
            return int(s)
        low = s.lower()
        for p_str, pname in (node.get('portNames') or {}).items():
            if str(pname).lower() == low:
                return int(p_str)
        m = re.fullmatch(r'ether(\d+)', low)
        if m:
            return int(m.group(1))
        raise McpError(-32602, f'Port not found on {node["name"]}: {port_ref}')

    @staticmethod
    def _unfold_rsc(text):
        return re.sub(r'\\\r?\n\s*', ' ', text or '')

    @classmethod
    def _extract_vlans_from_text(cls, vlan_text, addr_text='', dhcp_net_text=''):
        addr_by_if = {}
        for line in cls._unfold_rsc(addr_text).splitlines():
            m_addr = re.search(r'address=(?:"([^"]+)"|(\S+))', line)
            m_if = re.search(r'interface=(?:"([^"]+)"|(\S+))', line)
            if m_addr and m_if:
                ifn = m_if.group(1) or m_if.group(2)
                addr = (m_addr.group(1) or m_addr.group(2) or '').strip()
                if addr:
                    addr_by_if.setdefault(ifn, addr)
        dhcp_by_gw = {}
        for line in cls._unfold_rsc(dhcp_net_text).splitlines():
            m_net = re.search(r'address=(?:"([^"]+)"|(\S+))', line)
            m_gw = re.search(r'gateway=(?:"([^"]+)"|(\S+))', line)
            if m_net and m_gw:
                net = (m_net.group(1) or m_net.group(2) or '').strip()
                gw = (m_gw.group(1) or m_gw.group(2) or '').strip()
                if net and gw:
                    dhcp_by_gw.setdefault(gw, net)
        vlans_out = []
        seen = set()
        in_vlan = False
        for line in cls._unfold_rsc(vlan_text).splitlines():
            line = line.strip()
            if line.startswith('/'):
                prefix = re.match(r'^/interface(?:/|\s+)vlan(?:\s+|/|$)', line)
                in_vlan = bool(prefix)
                if not in_vlan:
                    continue
                line = line[prefix.end():].lstrip()
            if not in_vlan or not re.match(r'^(add|set)\s', line):
                continue
            m_vid = re.search(r'\bvlan-id=(\d+)\b', line)
            if not m_vid:
                continue
            vid = int(m_vid.group(1))
            if not 1 <= vid <= 4094 or vid in seen:
                continue
            seen.add(vid)
            m_nm = re.search(r'name=(?:"([^"]+)"|(\S+))', line)
            vname = str((m_nm.group(1) or m_nm.group(2)) if m_nm else f'VLAN{vid}')[:48]
            entry = {'id': vid, 'name': vname}
            m_cmt = re.search(r'comment=(?:"([^"]*)"|(\S+))', line)
            if m_cmt:
                cmt = (m_cmt.group(1) if m_cmt.group(1) is not None else m_cmt.group(2) or '').strip()
                if cmt:
                    entry['comment'] = cmt[:160]
            if addr_by_if.get(vname):
                iface_ip = str(addr_by_if[vname])[:48]
                ip_only = iface_ip.split('/')[0]
                entry['subnet'] = dhcp_by_gw.get(ip_only, iface_ip)[:48]
            vlans_out.append(entry)
        vlans_out.sort(key=lambda x: x['id'])
        return vlans_out

    def _sync_router_to_ui(self, slot, sync_script=False, replace_vlans=False):
        with self.lab.lock:
            node = self._resolve_node(slot, expected_kind='router')
            original = self.lab.lookup(node['id'])
        vlans_out = []
        source = 'script'
        patch = {}
        if node['status'] == 'running':
            creds = self.lab.credentials(node['id'])
            try:
                if_vlans = self._rest_call(node['id'], creds['username'], creds['password'], 'GET', 'interface/vlan')
                ip_addrs = self._rest_call(node['id'], creds['username'], creds['password'], 'GET', 'ip/address')
                addr_by_if = {}
                for a in (ip_addrs if isinstance(ip_addrs, list) else []):
                    ifname = a.get('interface')
                    if ifname and a.get('address') and ifname not in addr_by_if:
                        addr_by_if[ifname] = a['address']
                vlans_out = []
                seen_vids = set()
                for v in (if_vlans if isinstance(if_vlans, list) else []):
                    try:
                        vid = int(v.get('vlan-id'))
                    except (TypeError, ValueError):
                        continue
                    if not 1 <= vid <= 4094 or vid in seen_vids:
                        continue
                    seen_vids.add(vid)
                    vname = str(v.get('name') or f'VLAN{vid}')[:48]
                    entry = {'id': vid, 'name': vname}
                    if v.get('comment'):
                        entry['comment'] = str(v['comment'])[:160]
                    if addr_by_if.get(vname):
                        entry['subnet'] = str(addr_by_if[vname])[:48]
                    vlans_out.append(entry)
                vlans_out.sort(key=lambda x: x['id'])
                source = 'rest'
            except Exception:
                v_ssh = self._ssh_exec(node['id'], creds['username'], creds['password'], '/interface/vlan/export', timeout=15)
                a_ssh = self._ssh_exec(node['id'], creds['username'], creds['password'], '/ip/address/export', timeout=15)
                d_ssh = self._ssh_exec(node['id'], creds['username'], creds['password'], '/ip/dhcp-server/network/export', timeout=15)
                vlans_out = self._extract_vlans_from_text(v_ssh, a_ssh, d_ssh)
                source = 'ssh'
            if sync_script:
                rsc = self._ssh_exec(node['id'], creds['username'], creds['password'], '/export', timeout=40)
                if rsc.strip():
                    patch['script'] = rsc
        else:
            raw_script = original.get('script', '')
            if raw_script.strip():
                vlans_out = self._extract_vlans_from_text(raw_script, raw_script, raw_script)
            if not vlans_out:
                source = 'cached'
        with self.lab.lock:
            if self.lab.lookup(node['id']) is not original:
                raise McpError(-32000, 'Узел изменился во время синхронизации. Повторите запрос.')
            if vlans_out:
                previous = {v['id']: v for v in original.get('vlans', [])}
                merged = {} if replace_vlans and source in ('rest', 'ssh') else previous.copy()
                for vlan in vlans_out:
                    vid = vlan['id']
                    merged[vid] = {**previous.get(vid, {}), **vlan}
                patch['vlans'] = [merged[key] for key in sorted(merged)]
            if patch:
                self.lab.edit_node(node['id'], patch)
        return {'router': node['name'], 'slot': node['id'], 'source': source, 'vlans_synced': len(vlans_out), 'script_synced': bool(patch.get('script'))}

    def _router_auth(self, router_ref):
        node = self._resolve_node(router_ref, expected_kind='router')
        if node['status'] != 'running':
            raise McpError(-32000, f'Router {node["name"]} is not running (status={node["status"]})')
        creds = self.lab.credentials(node['id'])
        return node, creds['username'], creds['password']

    def _internal_http_port(self, slot):
        return self.lab.internal_ports(slot)['http']

    def _internal_ssh_port(self, slot):
        return self.lab.internal_ports(slot)['ssh']

    def _rest_call(self, slot, username, password, method, path, query=None, body=None):
        clean_path = path.lstrip('/')
        if clean_path.startswith('rest/'):
            clean_path = clean_path[5:]
        url = f'http://127.0.0.1:{self._internal_http_port(slot)}/rest/{clean_path}'
        if query:
            url += '?' + urllib.parse.urlencode(query)
        token = base64.b64encode(f'{username}:{password}'.encode()).decode('ascii')
        headers = {'Authorization': f'Basic {token}', 'Accept': 'application/json'}
        data = None
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode('utf-8', 'replace')
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode('utf-8', 'replace')
            raise RuntimeError(f'RouterOS REST HTTP {exc.code}: {detail}') from exc
        except (OSError, urllib.error.URLError) as exc:
            raise RuntimeError(f'RouterOS REST connection failed: {exc}') from exc

    def _ssh_exec(self, slot, username, password, command, timeout=25):
        port = self._internal_ssh_port(slot)
        cmd = [
            '/usr/bin/ssh',
            '-o', 'StrictHostKeyChecking=no',
            '-o', 'UserKnownHostsFile=/dev/null',
            '-o', 'LogLevel=ERROR',
            '-o', 'ConnectTimeout=6',
            '-o', 'PubkeyAuthentication=no',
            '-o', 'PreferredAuthentications=password',
            '-p', str(port),
            f'{username}@127.0.0.1',
            command,
        ]
        res = run_password_ssh(cmd, password, timeout)
        if res.returncode:
            reason = (res.stderr or res.stdout).strip()
            raise RuntimeError(f'SSH завершился с кодом {res.returncode}' + (f': {reason}' if reason else ''))
        return res.stdout.replace('\r\n', '\n')

    def _call_tool(self, name, args, *, user_role=None, use_gateway=True):
        if not tool_allowed(name, user_role):
            raise McpError(-32003, f'Tool unavailable for this role: {name}')
        try:
            if name == 'lab_topology':
                return self._text_result(self._build_topology(include_l3=bool(args.get('include_l3', True))))

            if name == 'lab_node_power':
                node = self._resolve_node(args.get('node'))
                action = args.get('action')
                if action not in ('start', 'stop'):
                    raise McpError(-32602, 'action must be "start" or "stop"')
                getattr(self.lab, action)(node['id'])
                return self._text_result({'id': node['id'], 'name': node['name'], 'requested': action})

            if name == 'lab_pc_command':
                node = self._resolve_node(args.get('node'), expected_kind='pc')
                command = args.get('command', '')
                return self._text_result(self.lab.pc_command(node['id'], command))

            if name == 'lab_link_state':
                link_id = args.get('link_id', '')
                patch_data = {}
                if 'disabled' in args:
                    patch_data['disabled'] = bool(args['disabled'])
                if 'delay_ms' in args:
                    patch_data['delayMs'] = int(args['delay_ms'])
                if 'jitter_ms' in args:
                    patch_data['jitterMs'] = int(args['jitter_ms'])
                if 'loss_pct' in args:
                    patch_data['lossPct'] = float(args['loss_pct'])
                self.lab.update_link_state(link_id, patch_data)
                return self._text_result({'link_id': link_id, **patch_data})

            if name == 'lab_audit':
                return self._text_result(run_network_audit(self.lab))

            if name == 'lab_failover_test':
                pc_ref = args.get('pc')
                pc_slot = self._resolve_node(pc_ref, expected_kind='pc')['id'] if pc_ref is not None else None
                target = str(args.get('target') or '8.8.8.8')
                link_id = args.get('link_id') or None
                try:
                    return self._text_result(run_failover_test(self.lab, pc_slot=pc_slot, target=target, link_id=link_id))
                except ValueError as exc:
                    raise McpError(-32602, str(exc)) from exc

            if name == 'lab_export_for_hardware':
                node = self._resolve_node(args.get('router'), expected_kind='router')
                return self._text_result(self.lab.export_production_config(node['id']))

            if name == 'lab_import_from_hardware':
                node = self._resolve_node(args.get('router'), expected_kind='router')
                raw_rsc = args.get('rsc') or ''
                if not isinstance(raw_rsc, str) or not raw_rsc.strip():
                    raise McpError(-32602, 'rsc text is required')
                adapted = adapt_rsc_for_chr(raw_rsc, ports=len(node['ports']))
                applied = False
                if args.get('apply_to_startup', True):
                    self.lab.edit_node(node['id'], {'script': adapted})
                    applied = True
                return self._text_result({
                    'router': node['name'],
                    'model': node.get('model') or 'CHR',
                    'ports': len(node['ports']),
                    'appliedToStartupScript': applied,
                    'adaptedRsc': adapted,
                })

            if name == 'lab_capsman_manage':
                node, user, pw = self._router_auth(args.get('router'))
                action = args.get('action', 'get')
                if action == 'get':
                    return self._text_result(get_wifi_state(self._rest_call, node['id'], user, pw))
                payload = {'action': action, **(args.get('params') or {})}
                return self._text_result(apply_wifi_action(self._rest_call, node['id'], user, pw, payload))

            if name == 'lab_design_audit':
                return self._text_result(run_design_audit(self.lab.graph))

            if name == 'lab_design_bom':
                return self._text_result(build_design_bom(self.lab.graph))

            if name == 'lab_generate_vendor_cli':
                node = self._resolve_node(args.get('node'))
                return self._text_result(generate_node_cli(self.lab.graph, node['id']))

            if name == 'mikrotik_list_routers':
                snapshot = self.lab.snapshot(include_scripts=False)
                routers = [n for n in snapshot['nodes'] if n.get('kind', 'router') == 'router']
                return self._text_result({'routers': routers})

            if use_gateway and name.startswith('mikrotik_') and name in self._gateway_tools():
                return self.lab.gateway.call_tool(name, args)

            if name == 'mikrotik_rest_request':
                node, user, pw = self._router_auth(args.get('router'))
                method = args.get('method', 'GET')
                path = args.get('path', '')
                if method not in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE') or not isinstance(path, str) or not path:
                    raise McpError(-32602, 'Valid method and path are required')
                res = self._rest_call(node['id'], user, pw, method, path, args.get('query'), args.get('body'))
                return self._text_result(res)

            if name == 'mikrotik_execute_cli':
                node, user, pw = self._router_auth(args.get('router'))
                command = args.get('command', '')
                if not isinstance(command, str) or not command.strip():
                    raise McpError(-32602, 'command is required')
                out = self._ssh_exec(node['id'], user, pw, command)
                return self._text_result(out)

            if name == 'mikrotik_export_config':
                node, user, pw = self._router_auth(args.get('router'))
                section = (args.get('section') or '').strip()
                if section and not section.startswith('/'):
                    section = '/' + section
                cmd = f'{section}/export' if section else '/export'
                if args.get('show_sensitive'):
                    cmd += ' show-sensitive'
                out = self._ssh_exec(node['id'], user, pw, cmd, timeout=40)
                return self._text_result(out)

            if name == 'mikrotik_get_interfaces':
                node, user, pw = self._router_auth(args.get('router'))
                data = {
                    'router': node['name'],
                    'interfaces': self._rest_call(node['id'], user, pw, 'GET', 'interface'),
                    'addresses': self._rest_call(node['id'], user, pw, 'GET', 'ip/address'),
                    'routes': self._rest_call(node['id'], user, pw, 'GET', 'ip/route'),
                }
                return self._text_result(data)

            if name == 'mikrotik_get_logs':
                node, user, pw = self._router_auth(args.get('router'))
                logs = self._rest_call(node['id'], user, pw, 'GET', 'log')
                topics = (args.get('topics') or '').lower()
                if topics and isinstance(logs, list):
                    logs = [entry for entry in logs if topics in str(entry.get('topics', '')).lower()]
                limit = int(args.get('limit', 50))
                if isinstance(logs, list):
                    logs = logs[-max(1, min(500, limit)):]
                return self._text_result({'router': node['name'], 'count': len(logs), 'logs': logs})

            if name == 'real_network_topology':
                if args.get('refresh'):
                    if user_role == 'viewer':
                        raise McpError(-32003, 'Refreshing real devices requires monitoring permissions')
                    self.lab.real.poll_now()
                return self._text_result(self.lab.real.snapshot(strip_access=True))

            if name == 'real_snmp_inspect':
                res = self.lab.real.inspect_snmp_deep(
                    slot=args.get('slot'),
                    host=args.get('host'),
                    community=args.get('community'),
                    custom_oid=args.get('oid'),
                )
                return self._text_result(res)

            if name == 'real_routeros_cli':
                slot = int(args['slot'])
                out = self.lab.real.run_cli(slot, str(args.get('command') or ''),
                                            read_only=user_role not in PRIVILEGED_TOOL_ROLES)
                return self._text_result({'slot': slot, 'output': out})

            if name == 'real_discover_network':
                res = self.lab.real.scan_network({
                    'cidrs': args.get('cidrs') or '',
                    'infraOnly': bool(args.get('infra_only', True)),
                })
                return self._text_result(res)

            if name == 'lab_manage_node':
                act = args.get('action')
                data = args.get('data') or {}
                if act == 'add':
                    with self.lab.lock:
                        self.lab.add_node(data)
                        added = self.lab.graph['nodes'][-1]
                        return self._text_result({'ok': True, 'action': 'add', 'slot': added['id'],
                                                  'name': added['name'], 'nodes_count': len(self.lab.graph['nodes'])})
                node = self._resolve_node(args.get('node'))
                slot = node['id']
                if act == 'delete':
                    self.lab.delete_nodes([slot])
                    return self._text_result({'ok': True, 'deleted': slot, 'name': node['name']})
                if act == 'get_script':
                    return self._text_result({'slot': slot, 'name': node['name'], 'script': self.lab.lookup(slot).get('script', '')})
                if act == 'set_script':
                    if not isinstance(data.get('script'), str):
                        raise McpError(-32602, 'Укажите текст скрипта')
                    self.lab.edit_node(slot, {'script': data['script']})
                    return self._text_result({'ok': True, 'slot': slot, 'name': node['name']})
                if act == 'update':
                    self.lab.edit_node(slot, data)
                    return self._text_result({'ok': True, 'slot': slot, 'name': node['name']})
                raise McpError(-32602, f'Unsupported action: {act}')

            if name == 'lab_manage_link':
                act = args.get('action')
                data = args.get('data') or {}
                if act == 'add':
                    ep_a = args.get('a') or {}
                    ep_b = args.get('b') or {}
                    with self.lab.lock:
                        na = self._resolve_node(ep_a.get('node'))
                        nb = self._resolve_node(ep_b.get('node'))
                        pa = self._resolve_port_num(na, ep_a.get('port'))
                        pb = self._resolve_port_num(nb, ep_b.get('port'))
                        created_link = self.lab.update_link({**data, 'a': [na['id'], pa], 'b': [nb['id'], pb]})
                    return self._text_result({'ok': True, 'link': created_link})
                lid = str(args.get('link_id') or '').strip()
                if not lid:
                    raise McpError(-32602, 'link_id is required')
                if act == 'delete':
                    self.lab.update_link(lid, delete=True)
                    return self._text_result({'ok': True, 'deleted': lid})
                if act == 'update':
                    link = self.lab.update_link_meta(lid, data, include_state=True)
                    return self._text_result({'ok': True, 'link_id': lid, 'link': link})
                raise McpError(-32602, f'Unsupported action: {act}')

            if name == 'lab_racks':
                inventory = self.lab.rack_view(None if args.get('action') == 'list' else args)
                inventory.pop('snapshot', None)
                return self._text_result(inventory)

            if name == 'lab_manage_groups_notes':
                act = args.get('action')
                gid = args.get('id')
                data = args.get('data') or {}
                if act == 'add_group':
                    grp = self.lab.add_group(data)
                    return self._text_result({'ok': True, 'group': grp})
                if act == 'update_group':
                    self.lab.edit_group(gid, data)
                    return self._text_result({'ok': True, 'id': gid})
                if act == 'delete_group':
                    self.lab.delete_group(gid)
                    return self._text_result({'ok': True, 'deleted': gid})
                if act == 'add_note':
                    nt = self.lab.add_note(data)
                    return self._text_result({'ok': True, 'note': nt})
                if act == 'update_note':
                    self.lab.edit_note(gid, data)
                    return self._text_result({'ok': True, 'id': gid})
                if act == 'delete_note':
                    self.lab.delete_note(gid)
                    return self._text_result({'ok': True, 'deleted': gid})
                raise McpError(-32602, f'Unsupported action: {act}')

            if name == 'lab_sync_from_router':
                sync_scr = args.get('sync_script') is True
                replace = args.get('replace_vlans') is True
                if args.get('router') is not None:
                    res = self._sync_router_to_ui(args['router'], sync_script=sync_scr, replace_vlans=replace)
                    return self._text_result({'synced': [res]})
                synced = []
                for nd in self.lab.snapshot(include_scripts=False)['nodes']:
                    if nd.get('kind', 'router') == 'router':
                        try:
                            synced.append(self._sync_router_to_ui(nd['id'], sync_script=sync_scr, replace_vlans=replace))
                        except Exception as exc:
                            synced.append({'router': nd['name'], 'slot': nd['id'], 'error': str(exc)})
                return self._text_result({'synced': synced})

            if name == 'lab_set_ui_mode':
                self.lab.set_ui_mode(args.get('ui_mode'))
                return self._text_result({'ok': True, 'uiMode': args.get('ui_mode')})

            if name == 'lab_configurations':
                act = args.get('action')
                if act == 'list':
                    return self._text_result(self.lab.list_configurations())
                if act == 'save':
                    return self._text_result(self.lab.save_configuration(args.get('name'), args.get('folder', '')))
                if act == 'load':
                    self.lab.load_configuration(args.get('id'), args.get('folder', ''), allow_legacy=args.get('allowLegacy') is True)
                    return self._text_result({'ok': True, 'loaded': args.get('id')})
                raise McpError(-32602, f'Unsupported action: {act}')

            if name == 'real_manage_topology':
                act = args.get('action')
                data = args.get('data') or {}
                if act == 'add_node':
                    return self._text_result(self.lab.real.add_node(data))
                if act == 'update_node':
                    return self._text_result(self.lab.real.edit_node(int(args['slot']), data))
                if act == 'delete_node':
                    return self._text_result(self.lab.real.delete_nodes([int(args['slot'])]))
                if act == 'add_link':
                    return self._text_result(self.lab.real.add_link(data))
                if act == 'update_link':
                    return self._text_result(self.lab.real.edit_link(str(args['link_id']), data))
                if act == 'delete_link':
                    return self._text_result(self.lab.real.delete_link(str(args['link_id'])))
                raise McpError(-32602, f'Unsupported action: {act}')

            raise McpError(-32601, f'Unknown tool: {name}')
        except McpError:
            raise
        except Exception as exc:
            return self._text_result(f'Error: {exc}', is_error=True)
