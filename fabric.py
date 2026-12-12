"""Connect QEMU's Ethernet ports and forward browser traffic to WebFig."""

import asyncio
from collections import OrderedDict, deque
import fcntl
import ipaddress
import json
import os
from pathlib import Path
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
PC_HELP = """ip                  показать IPv4-адрес и маршруты
dhcp                запросить адрес заново в режиме DHCP
ping HOST           отправить четыре ICMP-запроса
traceroute HOST     показать маршрут (IPv4)
port HOST PORT      проверить один TCP-порт
curl URL            показать заголовки и содержимое HTTP/HTTPS (до 32 КиБ)
help                показать команды"""


class TestPc:
    """Run a single Ethernet endpoint in its own unprivileged network namespace."""

    def __init__(self, port, mac, network, log):
        self.lock = threading.Lock()
        self.process = None
        self.control, worker = socket.socketpair()
        self.control.settimeout(18)
        self.reader = self.control.makefile('rb')
        self.files = tempfile.TemporaryDirectory(prefix='ml-pc-net-')
        try:
            with worker, socket.create_connection(('127.0.0.1', port), timeout=3) as wire:
                wire.setblocking(True)
                self.process = subprocess.Popen(
                    ['/usr/bin/unshare', '--user', '--map-root-user', '--net', '--mount',
                     '--propagation', 'private', '--', sys.executable, str(Path(__file__).resolve()),
                     str(wire.fileno()), str(worker.fileno()), mac, json.dumps(network), self.files.name],
                    pass_fds=(wire.fileno(), worker.fileno()), start_new_session=True,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                )
        except Exception:
            self.close()
            raise

    def wait_ready(self):
        reply = self.reader.readline(65536)
        if not reply or not json.loads(reply).get('ready'):
            raise RuntimeError('Не удалось запустить сетевой интерфейс ПК. Проверьте журнал run/.')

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


def apply_pc_network(settings, dns):
    pc_ip('-4', 'address', 'flush', 'dev', 'eth0')
    if settings.get('address'):
        pc_ip('address', 'add', settings['address'], 'dev', 'eth0')
    if settings.get('gateway'):
        pc_ip('route', 'replace', 'default', 'via', settings['gateway'], 'dev', 'eth0')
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


def acquire_pc_lease(mac, dns):
    header = struct.pack('!BBBB4sHH16x6s202x4s', 1, 1, 6, 0, secrets.token_bytes(4),
                         0, 0x8000, mac, b'\x63\x82\x53\x63')
    requested = b'\x37\x03\x01\x03\x06'
    deadline = time.monotonic() + 5
    with (socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client,
          socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0800)) as inbound):
        # DHCP replies may arrive before eth0 has an IPv4 address.
        inbound.bind(('eth0', 0x0800))
        client.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        client.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b'eth0\0')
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
    apply_pc_network(settings, dns)
    return f'IPv4 по DHCP: {settings["address"]}'


def pc_command(command, network, mac, dns):
    parts = command.split()
    if not parts or parts == ['help']:
        return PC_HELP
    if parts == ['ip']:
        addresses = pc_ip('-br', '-4', 'address', 'show', 'dev', 'eth0')
        return (addresses or 'eth0: IPv4 не назначен\n') + pc_ip('-4', 'route', 'show')
    if parts == ['dhcp']:
        if network['mode'] != 'dhcp':
            raise ValueError('Выберите режим DHCP в настройках ПК.')
        return acquire_pc_lease(mac, dns)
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


def run_pc(wire_fd, control_fd, mac_address, settings, files):
    mac = bytes.fromhex(mac_address.replace(':', ''))
    directory = Path(files)
    nss = directory / 'nsswitch.conf'
    nss.write_text(re.sub(r'^hosts:.*$', 'hosts: files dns', Path('/etc/nsswitch.conf').read_text(), flags=re.M))
    with (socket.socket(fileno=wire_fd) as wire, socket.socket(fileno=control_fd) as control,
          control.makefile('rb') as reader, (directory / 'resolv.conf').open('w+') as dns,
          open('/dev/net/tun', 'r+b', buffering=0) as tap):
        fcntl.ioctl(tap, 0x400454ca, struct.pack('16sH22x', b'eth0', 0x0002 | 0x1000))
        for path in (nss, directory / 'resolv.conf'):
            subprocess.run(['/usr/bin/mount', '--bind', str(path), f'/etc/{path.name}'], check=True, timeout=3)
        pc_ip('link', 'set', 'dev', 'eth0', 'address', mac_address, 'up')
        pc_ip('link', 'set', 'dev', 'lo', 'up')
        threading.Thread(target=forward_pc_frames, args=(tap.fileno(), wire, control), daemon=True).start()
        if settings['mode'] == 'static':
            apply_pc_network(settings, dns)
        else:
            try:
                acquire_pc_lease(mac, dns)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass  # The user can retry after connecting a DHCP server.
        control.sendall(b'{"ready":true}\n')
        while line := reader.readline(4096):
            try:
                output = pc_command(json.loads(line), settings, mac, dns)
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                output = f'Ошибка: {exc}'
            control.sendall(json.dumps({'output': output}, ensure_ascii=False).encode() + b'\n')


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

    def call(self, operation):
        return asyncio.run_coroutine_threadsafe(operation, self.loop).result(timeout=10)

    async def patch(self, links, switches, clouds):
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
        for endpoint in destinations:
            peer = self.streams.get(endpoint)
            if peer and peer.transport.get_write_buffer_size() < 262144:
                peer.writelines((header, frame))
        if self.captures:
            now_wall = time.time()
            for cap in self.captures.values():
                if cap['active'] and (local in cap['endpoints'] or bool(cap['endpoints'] & destinations)):
                    cap['frames'].append((now_wall, frame))

    async def capture_control(self, link_id, endpoints, action):
        eps = set(endpoints)
        if action == 'start':
            cap = self.captures.get(link_id)
            if not cap:
                cap = {'endpoints': eps, 'frames': deque(maxlen=5000), 'active': True, 'started': time.time()}
                self.captures[link_id] = cap
            else:
                cap['endpoints'] = eps
                cap['active'] = True
        elif action == 'stop':
            if cap := self.captures.get(link_id):
                cap['active'] = False
        elif action == 'clear':
            if cap := self.captures.get(link_id):
                cap['frames'].clear()
        cap = self.captures.get(link_id)
        return {'active': bool(cap and cap['active']), 'count': len(cap['frames']) if cap else 0}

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
    run_pc(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], json.loads(sys.argv[4]), sys.argv[5])
