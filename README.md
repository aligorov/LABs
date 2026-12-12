# MikroTik Lab (`LABs`)

Визуальная веб-лаборатория **MikroTik RouterOS CHR** поверх QEMU/KVM с поддержкой реальных моделей оборудования, адаптацией `.rsc`-конфигураций, встроенным **MCP-сервером для ИИ-агентов** и внешним доступом (WebFig, WinBox, SSH, RouterOS API).

## Возможности
- **Без ограничений — 37 моделей MikroTik (до 54 портов + 16K холст)**:
  - **Ядро / Маршрутизация**: `CCR2216-1G-12XS-2XQ`, `CCR2116-12G-4S+`, `CCR2004-16G-2S+`, `CCR2004-1G-12S+2XS`, `CCR1072-1G-8S+`, `CCR1036-8G-2S+`, `CCR1036-12G-4S`, `CCR1009-7G-1C-1S+`, `RB5009UG+S+`, `RB5009UPr+S+`, `RB4011iGS+`, `L009UiGS`, `hEX-RB750Gr3`, `hEX-S`, `hEX-refresh`.
  - **Коммутаторы CRS (до 54 портов)**: `CRS520-4XS-16XQ`, `CRS518-16XS-2XQ`, `CRS510-8XS-2XQ`, `CRS504-4XQ`, `CRS354-48G-4S+2Q+RM` (54 порта!), `CRS328-24P-4S+RM` (28 портов), `CRS326-24S+2Q+` (27 портов), `CRS326-24G-2S+`, `CRS317-1G-16S+`, `CRS312-4C+8XG`, `CRS310-8G+2S+`, `CRS309-1G-8S+`, `CRS305-1G-4S+`, `CSS610-8G-2S+`.
  - **Wi-Fi 6 / CAPsMAN / 5G**: `hAP-ax3`, `hAP-ax2`, `cAP-ax`, `wAP-ax`, `Chateau-5G-ax`, `Audience` + гибкий `CHR` (1–54 порта).
- **До 54 портов данных и порт управления** через несколько шин PCI. Новые CHR с 28 и более портами используют E1000 и минимум 512 МиБ RAM и 2 vCPU. Тип сетевого адаптера сохраняется вместе с диском в архиве.
- **Гибкие ресурсы и симуляция сети**:
  - Настройка **RAM (`128–4096 MiB`)** и **vCPU (`1–4`)** на каждый роутер;
  - **Разрыв линка (`Link Down / Up`)** без удаления кабеля (через QEMU QMP `set_link`) для отладки RSTP, VRRP и OSPF/BGP failover;
  - **Захват трафика `.pcap`** с любого кабеля стенда (скачивание для Wireshark);
  - Менеджер дополнительных пакетов **`.npk`** (`wireless`, `container`, `dude`, `iot`, `rose-storage`) из `all_packages-x86-<ver>.zip`.
- **Wi-Fi / CAPsMAN (официальная схема RouterOS v7 `/interface/wifi`)**:
  - Визуальное управление `CAPsMAN Manager`, `CAP Client`, `Security` (WPA2/WPA3, 802.11r FT), `Channel`, `Datapath` (VLAN ID, изоляция), `Configuration`, `Provisioning`, Remote CAPs и Registration Table + кнопка **«Развернуть Сквозной Wi-Fi (VLAN 911–912)»**.
- **Полный MCP Gateway (Rust `mikrotik-mcp-gateway` v3 + инструменты стенда)**:
  - Более **60 MCP-инструментов** на `/mcp` и `/mcp/sse`: все 56 инструментов `mikrotik_*` (Firewall, NAT, BGP/OSPF, VRRP, Wi-Fi/CAPsMAN, Bridge/VLAN, WireGuard, Packet Capture, Security Audit, Bulk Ops) + управление виртуальным стендом (`lab_topology`, `lab_link_state`, `lab_capsman_manage`, и др.) + встроенный **Gateway Dashboard** (`/gateway/dashboard`).
- **Удобный Web UI**:
  - сворачиваемые боковые панели, режим «Только занятые порты», авто-раскладка, быстрая CLI-диагностика, терминал QEMU (`xterm.js`), менеджер прошивок (SHA-256) и `.zip`-архивы стенда.

## Быстрая установка (Debian / Ubuntu / VM Proxmox)

```bash
curl -fsSL https://raw.githubusercontent.com/aligorov/LABs/main/install.sh | sudo bash
```

Или из локальной копии репозитория:

```bash
git clone https://github.com/aligorov/LABs.git
cd LABs
sudo ./install.sh
```

### Параметры `install.sh`
- `--topology <empty|enterprise>` — стартовая топология при первом развёртывании (`empty` по умолчанию). Для `enterprise` добавьте в `configs/` шаблоны из поля `config` в `examples/enterprise-21-topology.json`, затем запустите локальный установщик.
- `--bind <IPv4>` — явно зафиксировать IPv4-адрес для панели и проброшенных портов.
- `--port <PORT>` — HTTP-порт веб-панели (по умолчанию `8088`).
- `--install-dir <путь>` и `--user <имя>` — каталог программы и пользователь сервиса.

Настройки панели, топология, настройки встроенного MCP и каталог прошивок сохраняются в `lab.db` в каталоге состояния. При первом запуске после обновления лаборатория импортирует прежние настройки. Повторная установка использует сохранённые адрес и порт, если новые значения явно не переданы. Для изменения порта Gateway запустите от имени пользователя сервиса:

```bash
python3 -B /opt/mikrotik-lab-web/lab.py --configure --gateway-port 8089
```

Перезапустите сервис после изменения. Gateway хранит свои профили и политики в `gateway.db`.

## LXC-шаблон для Proxmox VE

Готовый архив для **local → CT Templates → Download from URL** доступен в [GitHub Releases](https://github.com/aligorov/LABs/releases/tag/pve-lxc-2026-12-13-console). При входе в консоль он показывает адрес панели и состояние сервисов. Повторный вывод — команда `lab-status`.

В уже созданном CT можно установить приветствие из его root-консоли:

```bash
curl -fsSL https://raw.githubusercontent.com/aligorov/LABs/main/install-lab-console.sh | bash
```

Для сборки шаблона на узле Proxmox выполните от `root`, указав свободный VMID и мост тестовой сети:

```bash
curl -fsSL https://raw.githubusercontent.com/aligorov/LABs/main/create-pve-template.sh |
  bash -s -- --vmid 9000 --rootfs-storage local-lvm \
    --net0 'name=eth0,bridge=vmbr0,ip=dhcp'
```

Скрипт загружает Debian 12 amd64 через `pveam`, устанавливает MikroTik Lab из GitHub, подключает KVM и TUN, проверяет панель, Gateway, QEMU и запуск тестового ПК. В SQLite шаблона сохраняются настройки панели. Каждый клон при первом запуске получает пустую топологию и собственные токены. Для хостов без KVM передайте `--tcg`. Параметр `--ref` задаёт ветку, тег или SHA коммита приложения.

```bash
pct clone 9000 9010 --full 1 --storage local-lvm --hostname mikrotik-lab
pct start 9010
pct exec 9010 -- ip -4 -br address show dev eth0
```

Панель клона доступна по `http://<IP-клона>:8088`. При статическом IPv4 назначьте клону собственный адрес через `pct set 9010 --net0 ...` до его запуска.

## Требования к ВМ
- Debian 12/13 или Ubuntu 22.04/24.04 (`x86_64`), желательно с включённой аппаратной виртуализацией (`/dev/kvm` / `host` CPU в Proxmox).
- Для запуска полного 21-узлового стенда рекомендуется от `4 vCPU` и `8 GiB RAM` (в работе занимает ~`3.5 GiB RAM`).

## Управление сервисом
```bash
sudo systemctl status mikrotik-lab-web.service
sudo journalctl -u mikrotik-lab-web.service -f
```
