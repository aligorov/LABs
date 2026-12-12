# MikroTik Lab (`LABs`)

Визуальная веб-лаборатория **MikroTik RouterOS CHR** поверх QEMU/KVM с поддержкой реальных моделей оборудования, адаптацией `.rsc`-конфигураций, встроенным **MCP-сервером для ИИ-агентов** и внешним доступом (WebFig, WinBox, SSH, RouterOS API).

## Возможности
- **Модели MikroTik (11 профилей)**: `CRS520-4XS-16XQ` (21 порт), `CRS510-8XS-2XQ` (11 портов), `CRS326-24S+2Q+` (27 портов), `CCR1036-8G-2S+`, `CCR1036-12G-4S`, `CCR2004-16G-2S+`, `CCR2116-12G-4S+`, `CRS309-1G-8S+`, `RB5009UG+S+`, `hEX-RB750Gr3` и произвольный `CHR` (1–27 портов) с точными именами интерфейсов (`qsfp28-*`, `sfp28-*`, `qsfpplus*`, `sfp-sfpplus*`, `ether*`).
- **Обход ограничения 18-го PCI NIC в CHR 7.x**: поддержка до 27 data-портов + `lab-mgmt` через `pci-bridge` и отфильтрованный dummy-интерфейс.
- **Удобный Web UI**:
  - режим **«Только занятые порты»** + раскрытие свободных портов на карточке с защитой от наложения;
  - **«Авто-раскладка»** по ролям сети (`NAT → ISP → SW-ISP → Ядро → Транзит/Зоны → Стойки`);
  - подсветка связей при наведении на узел или кабель, панорамирование `Space+drag`, массовые действия;
  - поиск, фильтры (`Все`, `Активные`, `Проблемы`) и запуск/остановка целых групп ролей;
  - встроенная **быстрая CLI-диагностика**, терминал QEMU (`xterm.js`), менеджер прошивок CHR с `download.mikrotik.com` (SHA-256) и экспорт/импорт `.zip`-архивов стенда.
- **MCP / ИИ и внешний доступ**: встроенный Streamable HTTP (`/mcp`) и SSE (`/mcp/sse`) MCP-сервер с Bearer-токеном + отображение всех проброшенных портов WinBox/SSH/REST/API.

## Быстрая установка (Debian / Ubuntu / VM Proxmox)

```bash
curl -fsSL https://raw.githubusercontent.com/aligorov/LABs/main/install.sh | sudo bash
```

Установить сразу с готовым 21-узловым Enterprise-стендом (`4 ISP → SW-ISP → 2× CRS520 VRRP+CTSYNC → CCR1036 + 4× CRS510 + 8× CRS326`):

```bash
curl -fsSL https://raw.githubusercontent.com/aligorov/LABs/main/install.sh | sudo bash -s -- --topology enterprise
```

Или из локальной копии репозитория:

```bash
git clone https://github.com/aligorov/LABs.git
cd LABs
sudo ./install.sh --topology enterprise
```

### Параметры `install.sh`
- `--topology <empty|enterprise>` — стартовая топология при первом развёртывании (`empty` по умолчанию).
- `--bind <IPv4>` — явно зафиксировать IPv4-адрес для панели и проброшенных портов.
- `--port <PORT>` — HTTP-порт веб-панели (по умолчанию `8088`).

## Требования к ВМ
- Debian 12/13 или Ubuntu 22.04/24.04 (`x86_64`), желательно с включённой аппаратной виртуализацией (`/dev/kvm` / `host` CPU в Proxmox).
- Для запуска полного 21-узлового стенда рекомендуется от `4 vCPU` и `8 GiB RAM` (в работе занимает ~`3.5 GiB RAM`).

## Управление сервисом
```bash
sudo systemctl status mikrotik-lab-web.service
sudo journalctl -u mikrotik-lab-web.service -f
```
