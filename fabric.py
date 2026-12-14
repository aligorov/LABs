"""Connect QEMU's Ethernet ports and forward browser traffic to WebFig."""

import asyncio
from collections import OrderedDict, deque
from contextlib import ExitStack
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import random
import re
import secrets
import selectors
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit


PC_NETWORK = {'mode': 'dhcp'}
PC_HELP = """ip                  показать интерфейсы, IPv4-адреса и маршруты
dhcp [ethN]         запросить IPv4 по DHCP (по умолчанию eth0)
ping HOST           отправить четыре ICMP-запроса
traceroute HOST     показать маршрут (IPv4)
port HOST PORT      проверить один TCP-порт
curl URL            показать заголовки и содержимое HTTP/HTTPS (до 32 КиБ)
serve http [PORT]   запустить встроенный HTTP-сервер на ПК (по умолч. 80)
serve stop          остановить встроенный HTTP-сервер
help                показать команды"""


class TestPc:
    """Connect a PC's Ethernet interfaces inside one unprivileged network namespace."""

    def __init__(self, endpoints, network, log):
        self.lock = threading.Lock()
        self.process = None
        self.control, worker = socket.socketpair()
        self.control.settimeout(18)
        self.reader = self.control.makefile('rb')
        self.files = tempfile.TemporaryDirectory(prefix='ml-pc-net-')
        try:
            with worker, ExitStack() as wires:
                interfaces = []
                for port, mac in endpoints:
                    wire = wires.enter_context(socket.create_connection(('127.0.0.1', port), timeout=3))
                    wire.setblocking(True)
                    interfaces.append((wire.fileno(), mac))
                self.process = subprocess.Popen(
                    ['/usr/bin/unshare', '--user', '--map-root-user', '--net', '--mount',
                     '--propagation', 'private', '--', sys.executable, str(Path(__file__).resolve()),
                     json.dumps(interfaces), str(worker.fileno()), json.dumps(network), self.files.name],
                    pass_fds=(worker.fileno(), *(fd for fd, _ in interfaces)), start_new_session=True,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                )
        except Exception:
            self.close()
            raise

    def wait_ready(self):
        reply = self.reader.readline(65536)
        if not reply or not json.loads(reply).get('ready'):
            raise RuntimeError('Не удалось запустить сетевой интерфейс ПК. Проверьте журнал run/.')

    def attach(self, cancelled=False):
        if cancelled and self.process:
            self.process.terminate()
        return self.process

    def execute(self, command):
        if not self.lock.acquire(blocking=False):
            raise ValueError('Дождитесь завершения команды на этом ПК.')
        try:
            self.control.sendall(json.dumps(command).encode() + b'\n')
            reply = self.reader.readline(262144)
            if not reply:
                raise RuntimeError('Терминал ПК отключён.')
            return json.loads(reply)
        finally:
            self.lock.release()

    def close(self):
        try:
            self.control.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.control.close()
        if self.process and self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
                self.process.wait(timeout=2)
            except ProcessLookupError:
                pass
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait()
        self.reader.close()
        self.files.cleanup()


def forward_pc_frames(tap, wire, control):
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(tap, selectors.EVENT_READ)
            selector.register(wire, selectors.EVENT_READ)
            while True:
                for key, _ in selector.select():
                    if key.fileobj == tap:
                        frame = os.read(tap, 65536)
                        wire.sendall(struct.pack('!I', len(frame)) + frame)
                    else:
                        header = wire.recv(4, socket.MSG_WAITALL)
                        if len(header) != 4:
                            return
                        size, = struct.unpack('!I', header)
                        if not 14 <= size <= 65536:
                            return
                        frame = wire.recv(size, socket.MSG_WAITALL)
                        if len(frame) != size:
                            return
                        os.write(tap, frame)
    except OSError:
        pass
    finally:
        try:
            control.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def pc_ip(*arguments):
    return subprocess.check_output(['/usr/bin/ip', *arguments], stderr=subprocess.STDOUT,
                                   text=True, timeout=3)


def apply_pc_network(settings, dns, interface='eth0'):
    pc_ip('-4', 'address', 'flush', 'dev', interface)
    if settings.get('address'):
        pc_ip('address', 'add', settings['address'], 'dev', interface)
    if interface != 'eth0':
        return  # Keep host-wide default route and DNS under the primary interface.
    if settings.get('gateway'):
        pc_ip('route', 'replace', 'default', 'via', settings['gateway'], 'dev', interface)
    dns.seek(0)
    dns.truncate()
    dns.write('options timeout:1 attempts:2\n')
    if settings.get('dns'):
        dns.write(f'nameserver {settings["dns"]}\n')
    dns.flush()


def dhcp_options(packet):
    options = {}
    offset = 240
    while offset < len(packet):
        option = packet[offset]
        offset += 1
        if option == 255:
            break
        if option == 0:
            continue
        if offset == len(packet):
            break
        size = packet[offset]
        offset += 1
        if offset + size > len(packet):
            break
        options[option] = packet[offset:offset + size]
        offset += size
    return options


def dhcp_exchange(client, inbound, header, mac, options, expected, deadline):
    message = header + options + b'\xff'
    while time.monotonic() < deadline:
        client.sendto(message.ljust(300, b'\0'), ('255.255.255.255', 67))
        window = min(deadline, time.monotonic() + 1)
        while time.monotonic() < window:
            inbound.settimeout(max(0.01, window - time.monotonic()))
            try:
                ip = inbound.recv(4096)
            except TimeoutError:
                break
            offset = (ip[0] & 15) * 4 if ip else 0
            if (offset < 20 or len(ip) < offset + 8 or ip[0] >> 4 != 4 or ip[9] != 17
                    or ip[6:8] not in (b'\x00\x00', b'\x40\x00')
                    or ip[offset:offset + 4] != b'\x00\x43\x00\x44'):
                continue
            packet = ip[offset + 8:]
            if (len(packet) < 241 or packet[:3] != b'\x02\x01\x06'
                    or packet[4:8] != header[4:8] or packet[28:34] != mac
                    or packet[236:240] != b'\x63\x82\x53\x63'):
                continue
            reply = dhcp_options(packet)
            if reply.get(53) == bytes([expected]):
                return packet[16:20], reply
            if expected == 5 and reply.get(53) == b'\x06':
                raise ValueError('Сервер DHCP отклонил запрос адреса.')
    raise ValueError('DHCP не ответил. Проверьте кабель и наличие DHCP-сервера.')


def acquire_pc_lease(mac, dns, interface='eth0'):
    header = struct.pack('!BBBB4sHH16x6s202x4s', 1, 1, 6, 0, secrets.token_bytes(4),
                         0, 0x8000, mac, b'\x63\x82\x53\x63')
    requested = b'\x37\x03\x01\x03\x06'
    deadline = time.monotonic() + 5
    with (socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client,
          socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0800)) as inbound):
        # DHCP replies may arrive before the interface has an IPv4 address.
        inbound.bind((interface, 0x0800))
        client.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        client.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b'\0')
        client.bind(('0.0.0.0', 68))
        address, offer = dhcp_exchange(client, inbound, header, mac, b'\x35\x01\x01' + requested, 2, deadline)
        server = offer.get(54, b'')
        if len(server) != 4:
            raise ValueError('Сервер DHCP не указал свой адрес.')
        address, reply = dhcp_exchange(client, inbound, header, mac,
                                       b'\x35\x01\x03\x32\x04' + address + b'\x36\x04' + server + requested,
                                       5, deadline)
    mask = socket.inet_ntoa(reply.get(1, b'\xff\xff\xff\x00')[:4])
    settings = {'address': str(ipaddress.IPv4Interface(f'{socket.inet_ntoa(address)}/{mask}'))}
    for key, option in (('gateway', 3), ('dns', 6)):
        if len(reply.get(option, b'')) >= 4:
            settings[key] = socket.inet_ntoa(reply[option][:4])
    apply_pc_network(settings, dns, interface)
    return f'IPv4 по DHCP: {settings["address"]}'


_PC_HTTP_SERVER = None


def _start_pc_http(port):
    global _PC_HTTP_SERVER
    if _PC_HTTP_SERVER is not None:
        _PC_HTTP_SERVER.shutdown()
        _PC_HTTP_SERVER.server_close()
        _PC_HTTP_SERVER = None

    class PcEchoHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            ip_out = pc_ip('-br', '-4', 'address', 'show', 'dev', 'eth0').strip()
            body = json.dumps({
                'ok': True,
                'path': self.path,
                'client': self.client_address[0],
                'serverIfaces': ip_out,
                'port': port,
            }, ensure_ascii=False, indent=2).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    srv = ThreadingHTTPServer(('0.0.0.0', port), PcEchoHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _PC_HTTP_SERVER = srv
    return f'HTTP-сервер запущен на 0.0.0.0:{port}'


def _stop_pc_http():
    global _PC_HTTP_SERVER
    if _PC_HTTP_SERVER is None:
        return 'HTTP-сервер не запущен.'
    _PC_HTTP_SERVER.shutdown()
    _PC_HTTP_SERVER.server_close()
    _PC_HTTP_SERVER = None
    return 'HTTP-сервер остановлен.'


def pc_command(command, network, macs, dns):
    parts = command.split()
    if not parts or parts == ['help']:
        return PC_HELP
    if parts == ['ip']:
        addresses = [
            pc_ip('-br', '-4', 'address', 'show', 'dev', name) or f'{name}: IPv4 не назначен\n'
            for name in macs
        ]
        return ''.join(addresses) + pc_ip('-4', 'route', 'show')
    if parts[0] == 'dhcp':
        interface = parts[1] if len(parts) == 2 else 'eth0'
        if len(parts) > 2 or interface not in macs:
            raise ValueError(f"Укажите интерфейс: {', '.join(macs)}.")
        if interface == 'eth0' and network['mode'] != 'dhcp':
            raise ValueError('Выберите режим DHCP в настройках ПК.')
        return acquire_pc_lease(macs[interface], dns, interface)
    if parts[0] == 'serve':
        if len(parts) >= 2 and parts[1] == 'stop':
            return _stop_pc_http()
        if len(parts) >= 2 and parts[1] == 'http':
            port = 80
            if len(parts) == 3:
                if not re.fullmatch(r'[0-9]{1,5}', parts[2]) or not 1 <= int(parts[2]) <= 65535:
                    raise ValueError('Укажите TCP-порт от 1 до 65535.')
                port = int(parts[2])
            try:
                return _start_pc_http(port)
            except OSError as exc:
                raise ValueError(f'Не удалось запустить HTTP на порту {port}: {exc}') from exc
        raise ValueError('Используйте serve http [PORT] или serve stop')
    action, *arguments = parts
    if action in ('ping', 'traceroute', 'port'):
        count = 2 if action == 'port' else 1
        if len(arguments) != count or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,253}', arguments[0]):
            raise ValueError(f'Используйте {action} HOST' + (' PORT' if action == 'port' else ''))
        host = arguments[0]
        if action == 'port':
            if not re.fullmatch(r'[0-9]{1,5}', arguments[1]) or not 1 <= int(arguments[1]) <= 65535:
                raise ValueError('Укажите TCP-порт от 1 до 65535.')
            with socket.create_connection((host, int(arguments[1])), timeout=3):
                return f'TCP {host}:{arguments[1]} — соединение установлено.'
        argv = (['/usr/bin/ping', '-4', '-n', '-c', '4', '-w', '6'] if action == 'ping' else
                ['/usr/bin/traceroute', '-4', '-I', '-n', '-m', '18', '-q', '1', '-w', '0.6'])
        argv += ['--', host]
    elif action == 'curl':
        if len(arguments) != 1:
            raise ValueError('Используйте curl http(s)://HOST/ПУТЬ')
        url = urlsplit(arguments[0])
        if url.scheme not in ('http', 'https') or not url.hostname or url.username is not None:
            raise ValueError('Укажите HTTP/HTTPS URL без учётных данных.')
        argv = ['/usr/bin/curl', '-q', '--ipv4', '--proto', '=http,https', '--globoff',
                '--noproxy', '*', '--silent', '--show-error', '--include', '--max-time', '8',
                '--max-filesize', '32768', '--', arguments[0]]
    else:
        raise ValueError('Неизвестная команда. Введите help.')
    result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=13,
                            env={'PATH': '/usr/bin', 'LANG': 'C.UTF-8'})
    output = result.stdout[:32768].decode('utf-8', 'replace')
    return output + (f'\nКод завершения: {result.returncode}' if result.returncode else '')


def run_pc(interfaces, control_fd, settings, files):
    directory = Path(files)
    nss = directory / 'nsswitch.conf'
    nss.write_text(re.sub(r'^hosts:.*$', 'hosts: files dns', Path('/etc/nsswitch.conf').read_text(), flags=re.M))
    with (socket.socket(fileno=control_fd) as control, control.makefile('rb') as reader,
          (directory / 'resolv.conf').open('w+') as dns, ExitStack() as resources):
        for path in (nss, directory / 'resolv.conf'):
            subprocess.run(['/usr/bin/mount', '--bind', str(path), f'/etc/{path.name}'], check=True, timeout=3)
        pc_ip('link', 'set', 'dev', 'lo', 'up')
        macs = {}
        for index, (wire_fd, mac_address) in enumerate(interfaces):
            name = f'eth{index}'
            wire = resources.enter_context(socket.socket(fileno=wire_fd))
            tap = resources.enter_context(open('/dev/net/tun', 'r+b', buffering=0))
            fcntl.ioctl(tap, 0x400454ca, struct.pack('16sH22x', name.encode(), 0x0002 | 0x1000))
            pc_ip('link', 'set', 'dev', name, 'address', mac_address, 'up')
            macs[name] = bytes.fromhex(mac_address.replace(':', ''))
            threading.Thread(target=forward_pc_frames, args=(tap.fileno(), wire, control), daemon=True).start()
        if settings['mode'] == 'static':
            apply_pc_network(settings, dns)
        else:
            try:
                acquire_pc_lease(macs['eth0'], dns)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass  # The user can retry after connecting a DHCP server.
        control.sendall(b'{"ready":true}\n')
        while line := reader.readline(4096):
            try:
                output = pc_command(json.loads(line), settings, macs, dns)
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                output = f'Ошибка: {exc}'
            control.sendall(json.dumps({'output': output}, ensure_ascii=False).encode() + b'\n')


def summarize_frame(frame):
    """Return a concise human-readable L2/L3 summary for a raw Ethernet frame."""
    if len(frame) < 14:
        return {'size': len(frame), 'proto': 'RUNT', 'src': '', 'dst': '', 'vlans': [], 'info': f'{len(frame)}B'}
    fmt_mac = lambda b: ':'.join(f'{x:02x}' for x in b)
    dst_mac = fmt_mac(frame[0:6])
    src_mac = fmt_mac(frame[6:12])
    offset = 12
    vlans = []
    ethertype = struct.unpack('!H', frame[offset:offset + 2])[0]
    while ethertype in (0x8100, 0x88a8) and offset + 4 <= len(frame):
        tci = struct.unpack('!H', frame[offset + 2:offset + 4])[0]
        vlans.append(tci & 0x0fff)
        offset += 4
        if offset + 2 > len(frame):
            break
        ethertype = struct.unpack('!H', frame[offset:offset + 2])[0]
    payload = frame[offset + 2:]
    proto = f'0x{ethertype:04x}'
    src, dst, info = src_mac, dst_mac, ''

    if ethertype <= 1500:
        proto = 'STP/802.3' if dst_mac.startswith('01:80:c2:00:00:00') else '802.3'
        info = f'len={ethertype}'
    elif ethertype == 0x0806 and len(payload) >= 28:
        proto = 'ARP'
        op = struct.unpack('!H', payload[6:8])[0]
        sip = socket.inet_ntoa(payload[14:18])
        tip = socket.inet_ntoa(payload[24:28])
        src, dst = sip, tip
        info = f'Who has {tip}? Tell {sip}' if op == 1 else f'{sip} is at {src_mac}'
    elif ethertype == 0x88cc:
        proto, info = 'LLDP', 'Neighbor discovery'
    elif ethertype == 0x8809:
        sub = payload[0] if payload else 0
        proto = 'LACP' if sub == 1 else 'SLOW'
        info = 'LACPDU' if sub == 1 else f'subtype={sub}'
    elif ethertype == 0x0800 and len(payload) >= 20:
        ihl = (payload[0] & 0x0f) * 4
        ip_proto = payload[9]
        src = socket.inet_ntoa(payload[12:16])
        dst = socket.inet_ntoa(payload[16:20])
        l4 = payload[ihl:] if ihl >= 20 else b''
        if ip_proto == 1 and len(l4) >= 4:
            proto = 'ICMP'
            ic_type = l4[0]
            info = {8: 'Echo Request', 0: 'Echo Reply', 3: 'Dest Unreach', 11: 'Time Exceeded'}.get(ic_type, f'type={ic_type}')
        elif ip_proto == 6 and len(l4) >= 14:
            proto = 'TCP'
            sp, dp = struct.unpack('!HH', l4[0:4])
            fl = l4[13]
            flags = ''.join(ch for bit, ch in ((2, 'S'), (16, 'A'), (1, 'F'), (4, 'R'), (8, 'P')) if fl & bit) or '.'
            info = f':{sp} → :{dp} [{flags}]'
        elif ip_proto == 17 and len(l4) >= 8:
            sp, dp = struct.unpack('!HH', l4[0:4])
            if {sp, dp} == {67, 68}:
                proto, info = 'DHCP', f'UDP :{sp} → :{dp}'
            elif dp == 53 or sp == 53:
                proto, info = 'DNS', f':{sp} → :{dp}'
            else:
                proto, info = 'UDP', f':{sp} → :{dp}'
        elif ip_proto == 89:
            proto, info = 'OSPF', f'{src} → {dst}'
        elif ip_proto == 112 and len(l4) >= 4:
            proto = 'VRRP'
            info = f'VRID={l4[1]} prio={l4[2]}'
        else:
            proto, info = f'IP/{ip_proto}', f'{len(payload)}B'
    elif ethertype == 0x86dd and len(payload) >= 40:
        proto = 'IPv6'
        info = f'{len(payload)}B'
    return {
        'size': len(frame),
        'srcMac': src_mac,
        'dstMac': dst_mac,
        'vlans': vlans,
        'proto': proto,
        'src': src,
        'dst': dst,
        'info': info,
    }


class Fabric:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.listeners = {}
        self.streams = {}
        self.domains = {}
        self.learned = OrderedDict()
        self.nat = {}
        self.web_servers = {}
        self.web_clients = {}
        self.captures = {}
        self.endpoint_links = {}
        self.impairments = {}
        self.port_vlan_policies = {}
        self.stats = {}
        self.last_delivery = {}

    def call(self, operation):
        return asyncio.run_coroutine_threadsafe(operation, self.loop).result(timeout=10)

    async def patch(self, links, switches, clouds, link_meta=None, switch_port_plans=None):
        # A chain of software switches is one Ethernet domain. Collapsing it
        # also prevents a redundant virtual cable from circulating frames.
        components = {}

        def join(first, second):
            connected = components.get(first, {first}) | components.get(second, {second})
            for endpoint in connected:
                components[endpoint] = connected

        for first, second in links:
            join(first, second)
        for slot, ports in switches.items():
            for port in ports[1:]:
                join((slot, ports[0]), (slot, port))
        self.domains = {}
        for endpoint, members in components.items():
            if endpoint not in self.domains and endpoint[0] not in switches:
                domain = frozenset(member for member in members if member[0] not in switches)
                self.domains.update(dict.fromkeys(domain, domain))
        self.learned.clear()

        self.port_vlan_policies = {}
        if switch_port_plans:
            for first, second in links:
                if first in switch_port_plans and second[0] not in switches:
                    self.port_vlan_policies[second] = switch_port_plans[first]
                if second in switch_port_plans and first[0] not in switches:
                    self.port_vlan_policies[first] = switch_port_plans[second]

        self.endpoint_links = {}
        self.impairments = {}
        for lid, meta in (link_meta or {}).items():
            self.endpoint_links[meta['a']] = lid
            self.endpoint_links[meta['b']] = lid
            self.impairments[lid] = {
                'delayMs': meta.get('delayMs', 0),
                'jitterMs': meta.get('jitterMs', 0),
                'lossPct': meta.get('lossPct', 0.0),
            }

        retired = self.nat.keys() - clouds.keys()
        retired.update(slot for slot, (process, _) in self.nat.items() if not process or process.returncode is not None)
        await asyncio.gather(*(self.close_nat(slot) for slot in retired))
        await asyncio.gather(*(self.open_nat(slot, clouds[slot]) for slot in clouds.keys() - self.nat.keys()))

    async def open_nat(self, slot, socket_path):
        socket_path.unlink(missing_ok=True)
        try:
            (port,) = await self.listen(slot, [1])
            process = await asyncio.create_subprocess_exec(
                'qemu-system-x86_64', '-machine', 'none', '-nodefaults', '-display', 'none',
                '-monitor', 'none', '-serial', 'none', '-m', '16M',
                '-qmp', f'unix:{socket_path},server=on,wait=off',
                '-net', f'socket,connect=127.0.0.1:{port}',
                '-net', f'user,net=10.78.{slot}.0/24,ipv6=off',
                stdout=asyncio.subprocess.DEVNULL,
            )
        except OSError as exc:
            print(f'NAT {slot}: {exc}', flush=True)
            await self.close_ports(slot)
            process = None
        self.nat[slot] = (process, socket_path)

    async def close_nat(self, slot):
        process, socket_path = self.nat.pop(slot)
        if process and process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), 2)
            except TimeoutError:
                process.kill()
                await process.wait()
        await self.close_ports(slot)
        socket_path.unlink(missing_ok=True)

    async def nat_status(self):
        return {slot: ('error' if not process or process.returncode is not None else
                       'running' if (slot, 1) in self.streams else 'starting')
                for slot, (process, _) in self.nat.items()}

    def _deliver_frame(self, endpoint, header, frame):
        peer = self.streams.get(endpoint)
        if peer and peer.transport.get_write_buffer_size() < 262144:
            peer.writelines((header, frame))

    def _record_link_traffic(self, lid, frame_len, dropped=False):
        st = self.stats.get(lid)
        if not st:
            st = {'pkts': 0, 'bytes': 0, 'dropped': 0, 'window': deque(maxlen=512)}
            self.stats[lid] = st
        now_m = time.monotonic()
        if dropped:
            st['dropped'] += 1
        else:
            st['pkts'] += 1
            st['bytes'] += frame_len
            st['window'].append((now_m, frame_len))

    def forward(self, local, header, frame):
        domain = self.domains.get(local)
        if not domain:
            return
        destinations = domain - {local}
        if len(domain) > 2:
            dst, src = frame[:6], frame[6:12]
            vlan = frame[14:16] if frame[12:14] in (b'\x81\x00', b'\x88\xa8') else b''
            if vlan:
                vlan = int.from_bytes(vlan) & 0x0fff
            now = time.monotonic()
            if not src[0] & 1:
                key = (domain, vlan, src)
                self.learned[key] = (local, now)
                self.learned.move_to_end(key)
                if len(self.learned) > 8192:
                    self.learned.popitem(last=False)
            known = self.learned.get((domain, vlan, dst))
            if known and known[0] in self.streams and now - known[1] < 300:
                destinations = {known[0]} - {local}

        src_lid = self.endpoint_links.get(local)
        recorded_lids = set()
        now_m = time.monotonic()
        in_pol = self.port_vlan_policies.get(local) if self.port_vlan_policies else None
        is_tagged = len(frame) >= 18 and frame[12:14] in (b'\x81\x00', b'\x88\xa8')
        frame_vid = (int.from_bytes(frame[14:16], 'big') & 0x0FFF) if is_tagged else None
        effective_vid = frame_vid
        if not is_tagged and in_pol and in_pol.get('pvid'):
            effective_vid = int(in_pol['pvid'])
        elif is_tagged and in_pol:
            allowed_in = set(in_pol.get('vlans') or []) | ({in_pol['pvid']} if in_pol.get('pvid') else set())
            if allowed_in and frame_vid not in allowed_in:
                return

        for endpoint in destinations:
            out_frame = frame
            out_header = header
            if self.port_vlan_policies and effective_vid is not None:
                out_pol = self.port_vlan_policies.get(endpoint)
                if out_pol:
                    allowed_out = set(out_pol.get('vlans') or []) | ({out_pol['pvid']} if out_pol.get('pvid') else set())
                    if allowed_out and effective_vid not in allowed_out:
                        continue
                    if out_pol.get('mode') == 'access' and is_tagged and out_pol.get('pvid') == effective_vid:
                        out_frame = frame[:12] + frame[16:]
                        out_header = len(out_frame).to_bytes(4, 'big')
                    elif out_pol.get('mode') == 'trunk' and not is_tagged and out_pol.get('pvid') != effective_vid:
                        tci = (effective_vid & 0x0FFF).to_bytes(2, 'big')
                        out_frame = frame[:12] + b'\x81\x00' + tci + frame[12:]
                        out_header = len(out_frame).to_bytes(4, 'big')

            lid = src_lid or self.endpoint_links.get(endpoint)
            imp = self.impairments.get(lid) if lid else None
            if imp:
                loss = imp.get('lossPct', 0.0)
                if loss > 0 and random.random() * 100.0 < loss:
                    if lid and lid not in recorded_lids:
                        self._record_link_traffic(lid, len(out_frame), dropped=True)
                        recorded_lids.add(lid)
                    continue
                if lid and lid not in recorded_lids:
                    self._record_link_traffic(lid, len(out_frame), dropped=False)
                    recorded_lids.add(lid)
                delay_ms = imp.get('delayMs', 0)
                jitter_ms = imp.get('jitterMs', 0)
                if delay_ms > 0 or jitter_ms > 0:
                    jit = random.uniform(-jitter_ms, jitter_ms) if jitter_ms > 0 else 0.0
                    delay_s = max(0.0, (delay_ms + jit) / 1000.0)
                    deliver_at = now_m + delay_s
                    if jitter_ms == 0:
                        deliver_at = max(deliver_at, self.last_delivery.get(endpoint, 0.0))
                    self.last_delivery[endpoint] = deliver_at
                    self.loop.call_later(max(0.0, deliver_at - now_m), self._deliver_frame, endpoint, out_header, out_frame)
                    continue
            elif lid and lid not in recorded_lids:
                self._record_link_traffic(lid, len(out_frame), dropped=False)
                recorded_lids.add(lid)
            self._deliver_frame(endpoint, out_header, out_frame)

        if self.captures:
            now_wall = time.time()
            for cap in self.captures.values():
                if not cap['active'] and cap.get('peek') and now_m - cap.get('last_peek', 0) > 25.0:
                    cap['peek'] = False
                    continue
                if (cap['active'] or cap.get('peek')) and (local in cap['endpoints'] or bool(cap['endpoints'] & destinations)):
                    cap['frames'].append((now_wall, frame))

    async def capture_control(self, link_id, endpoints, action):
        eps = set(endpoints)
        if action in ('start', 'peek'):
            cap = self.captures.get(link_id)
            if not cap:
                cap = {'endpoints': eps, 'frames': deque(maxlen=5000), 'active': action == 'start',
                       'peek': action == 'peek', 'started': time.time(), 'last_peek': time.monotonic()}
                self.captures[link_id] = cap
            else:
                cap['endpoints'] = eps
                cap['last_peek'] = time.monotonic()
                if action == 'start':
                    cap['active'] = True
                else:
                    cap['peek'] = True
        elif action == 'stop':
            if cap := self.captures.get(link_id):
                cap['active'] = False
                cap['peek'] = False
        elif action == 'clear':
            if cap := self.captures.get(link_id):
                cap['frames'].clear()
        cap = self.captures.get(link_id)
        return {'active': bool(cap and cap['active']), 'count': len(cap['frames']) if cap else 0}

    async def recent_packets(self, link_id, endpoints, limit=50):
        cap = self.captures.get(link_id)
        if not cap or (not cap['active'] and not cap.get('peek')):
            await self.capture_control(link_id, endpoints, 'peek')
            cap = self.captures.get(link_id)
        else:
            cap['last_peek'] = time.monotonic()
        frames = list(cap['frames'])[-limit:] if cap else []
        out = []
        for ts, pkt in frames:
            summary = summarize_frame(pkt)
            summary['ts'] = round(ts, 3)
            out.append(summary)
        return {
            'linkId': link_id,
            'active': bool(cap and cap['active']),
            'peek': bool(cap and cap.get('peek')),
            'totalCaptured': len(cap['frames']) if cap else 0,
            'frames': out,
        }

    async def export_pcap(self, link_id):
        cap = self.captures.get(link_id)
        frames = list(cap['frames']) if cap else []
        header = struct.pack('<IHHiIII', 0xa1b2c3d4, 2, 4, 0, 0, 65535, 1)
        chunks = [header]
        for ts, pkt in frames:
            sec = int(ts)
            usec = int((ts - sec) * 1_000_000)
            incl = min(len(pkt), 65535)
            chunks.append(struct.pack('<IIII', sec, usec, incl, len(pkt)))
            chunks.append(pkt[:incl])
        return b''.join(chunks)

    async def capture_status(self):
        return {
            link_id: {'active': cap['active'], 'count': len(cap['frames'])}
            for link_id, cap in self.captures.items()
            if cap['active'] or cap['frames']
        }

    async def snapshot_status(self):
        return (await self.nat_status(), await self.capture_status(), await self.link_stats_status())

    async def link_stats_status(self):
        now_m = time.monotonic()
        out = {}
        for lid, st in self.stats.items():
            recent_bytes = 0
            recent_pkts = 0
            for ts, sz in st['window']:
                if now_m - ts <= 3.0:
                    recent_bytes += sz
                    recent_pkts += 1
            out[lid] = {
                'pkts': st['pkts'],
                'bytes': st['bytes'],
                'dropped': st['dropped'],
                'bps': int(recent_bytes * 8 / 3.0),
                'pps': round(recent_pkts / 3.0, 1),
            }
        return out

    async def listen(self, slot, port_numbers):
        ports = []
        for port in port_numbers:
            endpoint = (slot, port)

            async def accept(reader, writer, local=endpoint):
                if local in self.streams:
                    writer.close()
                    return
                self.streams[local] = writer
                try:
                    while True:
                        header = await reader.readexactly(4)
                        size = struct.unpack('!I', header)[0]
                        if size < 14 or size > 65536:
                            break
                        frame = await reader.readexactly(size)
                        self.forward(local, header, frame)
                except (asyncio.IncompleteReadError, ConnectionError):
                    pass
                finally:
                    if self.streams.get(local) is writer:
                        del self.streams[local]
                    writer.close()

            server = await asyncio.start_server(accept, '127.0.0.1', 0)
            self.listeners[endpoint] = server
            ports.append(server.sockets[0].getsockname()[1])
        return ports

    async def open_web_ports(self, slot, bind, forwards):
        servers = self.web_servers.setdefault(slot, [])
        clients = self.web_clients.setdefault(slot, set())

        async def copy(source, destination):
            while data := await source.read(65536):
                destination.write(data)
                await destination.drain()
            if destination.can_write_eof():
                destination.write_eof()

        for port, target in forwards:
            async def accept(reader, writer, local=target):
                remote = None
                clients.add(writer)
                try:
                    upstream, remote = await asyncio.open_connection('127.0.0.1', local)
                    if not writer.is_closing():
                        await asyncio.gather(copy(reader, remote), copy(upstream, writer))
                except OSError:
                    pass
                finally:
                    clients.discard(writer)
                    writer.close()
                    if remote:
                        remote.close()

            servers.append(await asyncio.start_server(accept, bind, port))

    async def close_ports(self, slot):
        servers = self.web_servers.pop(slot, [])
        for server in servers:
            server.close()
        for writer in self.web_clients.pop(slot, set()):
            writer.close()
        for server in servers:
            await server.wait_closed()
        for endpoint in list(self.listeners):
            if endpoint[0] != slot:
                continue
            server = self.listeners.pop(endpoint)
            server.close()
            writer = self.streams.pop(endpoint, None)
            if writer:
                writer.close()
            await server.wait_closed()

    def close(self):
        for slot in list(self.nat):
            self.call(self.close_nat(slot))
        for slot in {slot for slot, port in list(self.listeners)} | self.web_servers.keys():
            self.call(self.close_ports(slot))
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join()
        self.loop.close()


if __name__ == '__main__':
    run_pc(json.loads(sys.argv[1]), int(sys.argv[2]), json.loads(sys.argv[3]), sys.argv[4])
