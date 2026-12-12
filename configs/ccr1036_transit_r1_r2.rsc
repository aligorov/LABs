# ==============================================================================
# Стыковка CCR1036 (Gate_Core, RouterOS 7.22) <-> CRS520-R1 / CRS520-R2 (Ядро)
# Назначение: выделенный L3-транзит по VLAN 1099 (10.1.248.0/29) через LACP
# Все объекты (интерфейсы, списки, маршруты, firewall) полностью подписаны!
#
# Определение портов обмена и IP:
#   - Порт на CCR1036 (готов сразу без переключений): ether4 (1G RJ45, свободен)
#     -> соединить патчкордом с CRS520-R1 порт sfp28-4 (модуль SFP-1G-T).
#     Примечание: даже с 1 кабелем VLAN 1099 ходит через MLAG ISL к R1 и R2.
#   - Рекомендуемый 10G HA вариант (после освобождения портов из бриджа B-Lan):
#     sfp-sfpplus1 -> CRS520-R1:sfp28-4 и sfp-sfpplus2 -> CRS520-R2:sfp28-4
#     (на CRS520 уже настроен bond-ccr1036 с mlag-id=2 на sfp28-4 у R1 и R2;
#     при переходе на 10G достаточно удалить sfp-sfpplus1/2 из bridge B-Lan и
#     выполнить: /interface bonding set bond-crs520 slaves=sfp-sfpplus1,sfp-sfpplus2).
#
#   - Транзитная подсеть: 10.1.248.0/29 (маска 255.255.255.248):
#       10.1.248.1      — VRRP VIP ядра CRS520 (шлюз для маршрутов CCR1036 -> CRS520)
#       10.1.248.2/29   — CRS520-R1 (vlan-1099)
#       10.1.248.3/29   — CRS520-R2 (vlan-1099)
#       10.1.248.4/29   — CCR1036 (vlan1099)
#       (.252/30 — зарезервировано под VLAN 1097 SYNC, не затрагивается)
#
# Как применить на CCR1036:
#   1. Загрузить файл на CCR1036 (WinBox -> Files)
#   2. Включить Safe Mode (кнопка Safe Mode в WinBox или Ctrl+X в терминале)
#   3. Выполнить: /import ccr1036_transit_r1_r2.rsc
#   4. Подключить кабель ether4 <-> CRS520-R1:sfp28-4, проверить /ping 10.1.248.1
# ==============================================================================

# 1. Выделенный транзитный LACP-бонд (отдельно от B-Lan, без утечки VLAN 1 и 110)
:if ([:len [/interface bonding find where name="bond-crs520"]] = 0) do={
  /interface bonding add name=bond-crs520 mode=802.3ad lacp-mode=active lacp-rate=1sec transmit-hash-policy=layer-3-and-4 mtu=1500 slaves=ether4 disabled=no comment="Транзит LACP к ядру CRS520-R1/R2"
} else={
  /interface bonding set [find where name="bond-crs520"] comment="Транзит LACP к ядру CRS520-R1/R2"
}

# 2. Транзитный VLAN 1099 поверх bond-crs520
:if ([:len [/interface vlan find where name="vlan1099"]] = 0) do={
  /interface vlan add name=vlan1099 vlan-id=1099 interface=bond-crs520 mtu=1500 disabled=no comment="Транзитный L3 VLAN 1099 к ядру CRS520-R1/R2"
} else={
  /interface vlan set [find where name="vlan1099"] comment="Транзитный L3 VLAN 1099 к ядру CRS520-R1/R2"
}

# 3. IP-адрес транзита CCR1036
:if ([:len [/ip address find where interface="vlan1099"]] = 0) do={
  /ip address add address=10.1.248.4/29 network=10.1.248.0 interface=vlan1099 disabled=no comment="Транзит CCR1036 <-> CRS520 (VIP=.1, R1=.2, R2=.3)"
} else={
  /ip address set [find where interface="vlan1099"] comment="Транзит CCR1036 <-> CRS520 (VIP=.1, R1=.2, R2=.3)"
}

# 4. Включение vlan1099 в доверенные списки интерфейсов CCR1036 (не Wan!)
:if ([:len [/interface list member find where list="Lan" and interface="vlan1099"]] = 0) do={
  /interface list member add list=Lan interface=vlan1099 comment="Транзит к ядру CRS520"
}
:if ([:len [/interface list member find where list="Lan_input" and interface="vlan1099"]] = 0) do={
  /interface list member add list=Lan_input interface=vlan1099 comment="Доступ к CCR1036 со стороны транзита CRS520"
}
:if ([:len [/interface list member find where list="Access" and interface="vlan1099"]] = 0) do={
  /interface list member add list=Access interface=vlan1099 comment="Доверенный транзит CRS520 (разрешение input)"
}

# 5. Адресный список новых подсетей CRS520 (Зона ЦОД + Зоны 1..7 + Сквозной Wi-Fi)
# Внимание: 10.3.1.0/24 (vlan3001 X5 на CCR1036) намеренно исключена во избежание петли!
/ip firewall address-list
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.1.0.0/16"]] = 0) do={ add list=CRS520_NEW_NETS address=10.1.0.0/16 comment="CRS520: ЦОД (VLAN 1001-1099, loopback)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.2.0.0/16"]] = 0) do={ add list=CRS520_NEW_NETS address=10.2.0.0/16 comment="CRS520: Зона 1 База (VLAN 101-190)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.3.0.0/24"]] = 0) do={ add list=CRS520_NEW_NETS address=10.3.0.0/24 comment="CRS520: Зона 2 Менеджмент (VLAN 201)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.3.2.0/23"]] = 0) do={ add list=CRS520_NEW_NETS address=10.3.2.0/23 comment="CRS520: Зона 2 резерв (10.3.2.0/23)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.3.4.0/22"]] = 0) do={ add list=CRS520_NEW_NETS address=10.3.4.0/22 comment="CRS520: Зона 2 резерв (10.3.4.0/22)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.3.8.0/21"]] = 0) do={ add list=CRS520_NEW_NETS address=10.3.8.0/21 comment="CRS520: Зона 2 резерв (10.3.8.0/21)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.3.16.0/20"]] = 0) do={ add list=CRS520_NEW_NETS address=10.3.16.0/20 comment="CRS520: Зона 2 резерв (10.3.16.0/20)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.3.32.0/19"]] = 0) do={ add list=CRS520_NEW_NETS address=10.3.32.0/19 comment="CRS520: Зона 2 резерв (10.3.32.0/19)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.3.64.0/18"]] = 0) do={ add list=CRS520_NEW_NETS address=10.3.64.0/18 comment="CRS520: Зона 2 резерв (10.3.64.0/18)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.3.128.0/17"]] = 0) do={ add list=CRS520_NEW_NETS address=10.3.128.0/17 comment="CRS520: Зона 2 резерв (10.3.128.0/17)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.4.0.0/16"]] = 0) do={ add list=CRS520_NEW_NETS address=10.4.0.0/16 comment="CRS520: Зона 3 Холодильник (VLAN 301-332)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.5.0.0/16"]] = 0) do={ add list=CRS520_NEW_NETS address=10.5.0.0/16 comment="CRS520: Зона 4 Сухой (VLAN 401-432)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.6.0.0/16"]] = 0) do={ add list=CRS520_NEW_NETS address=10.6.0.0/16 comment="CRS520: Зона 5 Генезис (VLAN 501-532)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.7.0.0/16"]] = 0) do={ add list=CRS520_NEW_NETS address=10.7.0.0/16 comment="CRS520: Зона 6 Снежана (VLAN 601-632)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.8.0.0/16"]] = 0) do={ add list=CRS520_NEW_NETS address=10.8.0.0/16 comment="CRS520: Зона 7 Зебра (VLAN 701-732)" }
:if ([:len [find where list="CRS520_NEW_NETS" and address="10.9.0.0/16"]] = 0) do={ add list=CRS520_NEW_NETS address=10.9.0.0/16 comment="CRS520: Сквозной Wi-Fi (VLAN 911-920)" }

# 6. Обратные статические маршруты CCR1036 -> VRRP VIP CRS520 (10.1.248.1)
# Примечание: для 10.1.248.0/29 побеждает connected-маршрут vlan1099 (distance=0).
# Подсеть 10.3.0.0/16 разбита вокруг 10.3.1.0/24 (vlan3001 X5 на CCR1036).
# Явные команды с явными comment="..." (идемпотентно, безопасно при повторном импорте):
/ip route
:if ([:len [find where dst-address="10.1.0.0/16" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.1.0.0/16 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: ЦОД (VLAN 1001-1099, loopback)" } else={ set [find where dst-address="10.1.0.0/16" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: ЦОД (VLAN 1001-1099, loopback)" }
:if ([:len [find where dst-address="10.2.0.0/16" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.2.0.0/16 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 1 База (VLAN 101-190)" } else={ set [find where dst-address="10.2.0.0/16" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 1 База (VLAN 101-190)" }
:if ([:len [find where dst-address="10.3.0.0/24" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.3.0.0/24 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 2 База Менеджмент (VLAN 201)" } else={ set [find where dst-address="10.3.0.0/24" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 2 База Менеджмент (VLAN 201)" }
:if ([:len [find where dst-address="10.3.2.0/23" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.3.2.0/23 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (после 10.3.1.0/24)" } else={ set [find where dst-address="10.3.2.0/23" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (после 10.3.1.0/24)" }
:if ([:len [find where dst-address="10.3.4.0/22" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.3.4.0/22 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.4.0/22)" } else={ set [find where dst-address="10.3.4.0/22" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.4.0/22)" }
:if ([:len [find where dst-address="10.3.8.0/21" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.3.8.0/21 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.8.0/21)" } else={ set [find where dst-address="10.3.8.0/21" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.8.0/21)" }
:if ([:len [find where dst-address="10.3.16.0/20" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.3.16.0/20 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.16.0/20)" } else={ set [find where dst-address="10.3.16.0/20" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.16.0/20)" }
:if ([:len [find where dst-address="10.3.32.0/19" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.3.32.0/19 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.32.0/19)" } else={ set [find where dst-address="10.3.32.0/19" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.32.0/19)" }
:if ([:len [find where dst-address="10.3.64.0/18" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.3.64.0/18 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.64.0/18)" } else={ set [find where dst-address="10.3.64.0/18" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.64.0/18)" }
:if ([:len [find where dst-address="10.3.128.0/17" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.3.128.0/17 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.128.0/17)" } else={ set [find where dst-address="10.3.128.0/17" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 2 резерв (10.3.128.0/17)" }
:if ([:len [find where dst-address="10.4.0.0/16" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.4.0.0/16 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 3 Холодильник (VLAN 301-332)" } else={ set [find where dst-address="10.4.0.0/16" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 3 Холодильник (VLAN 301-332)" }
:if ([:len [find where dst-address="10.5.0.0/16" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.5.0.0/16 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 4 Сухой (VLAN 401-432)" } else={ set [find where dst-address="10.5.0.0/16" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 4 Сухой (VLAN 401-432)" }
:if ([:len [find where dst-address="10.6.0.0/16" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.6.0.0/16 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 5 Генезис (VLAN 501-532)" } else={ set [find where dst-address="10.6.0.0/16" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 5 Генезис (VLAN 501-532)" }
:if ([:len [find where dst-address="10.7.0.0/16" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.7.0.0/16 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 6 Снежана (VLAN 601-632)" } else={ set [find where dst-address="10.7.0.0/16" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 6 Снежана (VLAN 601-632)" }
:if ([:len [find where dst-address="10.8.0.0/16" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.8.0.0/16 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Зона 7 Зебра (VLAN 701-732)" } else={ set [find where dst-address="10.8.0.0/16" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Зона 7 Зебра (VLAN 701-732)" }
:if ([:len [find where dst-address="10.9.0.0/16" and gateway="10.1.248.1" and routing-table="main"]] = 0) do={ add dst-address=10.9.0.0/16 gateway=10.1.248.1 distance=1 routing-table=main scope=30 target-scope=10 disabled=no comment="CRS520 -> VIP 10.1.248.1: Сквозной Wi-Fi (VLAN 911-920)" } else={ set [find where dst-address="10.9.0.0/16" and gateway="10.1.248.1" and routing-table="main"] comment="CRS520 -> VIP 10.1.248.1: Сквозной Wi-Fi (VLAN 911-920)" }

# 7. Подписываем существующие безымянные маршруты CCR1036 (НЕ перезаписывая уже подписанные!)
/ip route
:foreach r in=[find where dst-address="10.23.45.0/24" and gateway="10.0.0.6" and routing-table="Wireguard_IP"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR Wireguard_IP: удалённая подсеть (через 10.0.0.6)" } }
:foreach r in=[find where dst-address="192.168.6.0/24" and gateway="172.15.40.1" and routing-table="main"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="Удалённая сеть объекта G / trassirg (через l2tp-Gobject 172.15.40.1)" } }
:foreach r in=[find where dst-address="172.16.33.0/24" and gateway="10.0.3.186" and routing-table="EVE"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR EVE: подсеть 172.16.33.0/24 (через 10.0.3.186)" } }
:foreach r in=[find where dst-address="192.168.30.0/24" and gateway="USA_SSTP" and routing-table="main"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="Удалённая сеть США (через туннель USA_SSTP)" } }
:foreach r in=[find where dst-address="172.16.111.0/24" and gateway="sstp-amsterdam" and routing-table="main"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="Удалённая сеть Нидерланды (через туннель sstp-amsterdam)" } }
:foreach r in=[find where dst-address="172.16.21.0/29" and gateway="172.16.100.2" and routing-table="main"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="Удалённая сеть за mainvpn_wg (через 172.16.100.2)" } }
:foreach r in=[find where dst-address="172.16.166.2/32" and gateway="172.16.100.2" and routing-table="main"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="Узел 172.16.166.2 за mainvpn_wg (через 172.16.100.2)" } }
:foreach r in=[find where dst-address="172.16.119.254/32" and gateway="172.16.100.2" and routing-table="main"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="Узел 172.16.119.254 за mainvpn_wg (через 172.16.100.2)" } }
:foreach r in=[find where dst-address="172.18.10.21/32" and gateway="10.10.41.208" and routing-table="main"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="Узел 172.18.10.21 через хост 10.10.41.208 (vlan40)" } }
:foreach r in=[find where dst-address="10.128.4.0/24" and gateway="172.16.100.2" and routing-table="kolomenskiy"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR Kolomenskiy: основная сеть + DNS .101 (через mainvpn_wg)" } }
:foreach r in=[find where dst-address="10.128.3.0/24" and gateway="172.16.100.2" and routing-table="kolomenskiy"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR Kolomenskiy: подсеть 10.128.3.0/24 (через mainvpn_wg)" } }
:foreach r in=[find where dst-address="10.128.7.0/24" and gateway="172.16.100.2" and routing-table="kolomenskiy"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR Kolomenskiy: подсеть 10.128.7.0/24 (через mainvpn_wg)" } }
:foreach r in=[find where dst-address="37.77.107.26/32" and gateway="172.16.100.2" and routing-table="kolomenskiy"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR Kolomenskiy: внешний узел 37.77.107.26 (через mainvpn_wg)" } }
:foreach r in=[find where dst-address="172.16.88.0/24" and gateway="172.16.234.1" and routing-table="main"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="Удалённая сеть ObjectZH2 (через 172.16.234.1)" } }
:foreach r in=[find where dst-address="172.16.6.0/24" and gateway="172.16.83.1" and routing-table="main"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="Удалённая сеть Moskov2 (подсеть 172.16.6.0/24 через 172.16.83.1)" } }
:foreach r in=[find where dst-address="172.16.7.0/24" and gateway="172.16.83.1" and routing-table="main"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="Удалённая сеть Moskov2 (подсеть 172.16.7.0/24 через 172.16.83.1)" } }
:foreach r in=[find where dst-address="0.0.0.0/0" and gateway="172.16.8.1" and routing-table="zapreshenka"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR zapreshenka: основной шлюз wg_amsterdam (dist=1)" } }
:foreach r in=[find where dst-address="0.0.0.0/0" and gateway="sstp-amsterdam" and routing-table="zapreshenka"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR zapreshenka: резервный шлюз sstp-amsterdam (dist=2)" } }
:foreach r in=[find where dst-address="0.0.0.0/0" and gateway="172.16.7.1" and routing-table="zapreshenka"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR zapreshenka: резерв 2 через 172.16.7.1 (dist=2)" } }
:foreach r in=[find where dst-address="0.0.0.0/0" and gateway="172.16.55.1" and routing-table="zapreshenka"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR zapreshenka: резерв 3 через 172.16.55.1 (dist=3)" } }
:foreach r in=[find where dst-address="0.0.0.0/0" and gateway="172.16.200.1" and routing-table="zapreshenka"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR zapreshenka: резерв wg_HK (отключён)" } }
:foreach r in=[find where dst-address="0.0.0.0/0" and gateway="172.16.100.2" and routing-table="amster_vpn"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR amster_vpn: основной шлюз mainvpn_wg (dist=1)" } }
:foreach r in=[find where dst-address="0.0.0.0/0" and gateway="sstp-amsterdam" and routing-table="amster_vpn"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR amster_vpn: резервный шлюз sstp-amsterdam (dist=2)" } }
:foreach r in=[find where dst-address="0.0.0.0/0" and gateway="172.16.8.1" and routing-table="teletga"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR teletga: основной шлюз wg_amsterdam (dist=1)" } }
:foreach r in=[find where dst-address="0.0.0.0/0" and gateway="172.16.200.1" and routing-table="teletga"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="PBR teletga: резерв wg_HK (отключён)" } }
:foreach r in=[find where dst-address="194.87.131.67/32" and gateway="81.24.113.77" and routing-table="main"] do={ :if ([:len [get $r comment]] = 0) do={ set $r comment="Резерв к BUS 194.87.131.67 через SEVEREN (отключён)" } }

# 8. Firewall Filter: вставка разрешений ДО финальных drop-правил CCR1036
{
  :local fwdDrop [/ip firewall filter find where chain="forward" action="drop" comment~"Obrubaem vse ostal"]
  :if ([:len $fwdDrop] = 0) do={
    :set fwdDrop [/ip firewall filter find where chain="forward" action="drop" connection-nat-state="!dstnat"]
  }
  :local wanDrop [/ip firewall filter find where chain="forward" action="drop" out-interface-list="Wan" src-address-list="!PC"]

  :if ([:len $fwdDrop] > 0) do={
    :local anchorFwd ($fwdDrop->0)
    :if ([:len [/ip firewall filter find where comment="Транзит CRS520 -> CCR1036 LAN/VPN (VLAN 1099)"]] = 0) do={
      /ip firewall filter add action=accept chain=forward in-interface=vlan1099 out-interface-list=!Wan src-address-list=CRS520_NEW_NETS place-before=$anchorFwd comment="Транзит CRS520 -> CCR1036 LAN/VPN (VLAN 1099)"
    }
    :if ([:len [/ip firewall filter find where comment="Транзит CCR1036 LAN/VPN -> CRS520 (VLAN 1099)"]] = 0) do={
      /ip firewall filter add action=accept chain=forward in-interface-list=!Wan out-interface=vlan1099 dst-address-list=CRS520_NEW_NETS place-before=$anchorFwd comment="Транзит CCR1036 LAN/VPN -> CRS520 (VLAN 1099)"
    }
  } else={
    :put "WARN: anchor rule forward drop not found, add forward accept rules manually above final drop!"
  }

  # Заготовка для выпуска сетей CRS520 в Интернет через CCR1036 (сейчас disabled=yes):
  :if ([:len $wanDrop] > 0) do={
    :local anchorWan ($wanDrop->0)
    :if ([:len [/ip firewall filter find where comment~"Транзит CRS520 -> WAN"]] = 0) do={
      /ip firewall filter add action=accept chain=forward disabled=yes in-interface=vlan1099 out-interface-list=Wan src-address-list=CRS520_NEW_NETS place-before=$anchorWan comment="Транзит CRS520 -> WAN через CCR1036 (включить при переключении шлюза)"
    }
  }
}

# ==============================================================================
# Примечания по существующим правилам CCR1036:
# 1. NAT: общее правило srcnat masquerade out-interface-list=Wan уже есть;
#    правило masquerade src-address=10.10.20.165 без out-interface при необходимости
#    сузить на out-interface-list=!Lan чтобы не NAT-ить трафик к CRS520.
# 2. WinBox/SSH к CCR1036 из новой админ-сети ЦОД/Зон: при необходимости добавьте
#    10.1.0.0/24, 10.2.0.0/24 и 10.1.248.0/29 в /ip service (winbox/ssh).
# 3. Hairpin NAT на 10.10.21.8: при обращении хостов CRS520 по внешним DNS-именам
#    добавить CRS520-подсети в address-list "Hairpin NAT".
# ==============================================================================
