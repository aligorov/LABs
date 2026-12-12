# ==============================================================================
# Типовой конфиг коммутатора уровня доступа CRS510-8XS-2XQ — CRS510-Z3 (З3 Холодильник)
# Создан по эталону рабочего CRS510-Z1 (снимок seq=67, RouterOS 7.26beta7)
#
# Параметры этой зоны:
#   Identity       : CRS510-Z3
#   Management VLAN: 301 (vlan-301, DHCP-клиент -> пул 10.4.0.x на CRS520)
#   Шлюз / DNS     : 10.4.0.1
#   Сервера NTP    : 10.4.0.2, 10.4.0.3
#   OOB (ether1)   : 192.168.88.5/24 (вне бриджа, доступ только через MGMT)
#   Аплинк MLAG    : bond-core (LACP 802.3ad: qsfp28-1-1 -> R1 qsfp28-3-1, qsfp28-2-1 -> R2 qsfp28-3-1, MTU 9000)
#   Ядро CRS520    : bond-crs510-z3 (mlag-id=4) — аплинк и таблица VLAN преднастроены на R1 и R2
#   L3HW / ASIC    : l3-hw-offloading=no на switch1 (L2-коммутация, LACP и Switch ACL в ASIC; L3HW на R1/R2)
#   Арендаторы     : VLAN 381..390 (10.4.160..232.0/24) + ASIC ACL (switch1)
#
# Применение на новом CRS510 (безопасно на чистом конфиге или после reset-configuration):
#   1. Подключиться через WinBox (по MAC или 192.168.88.1), загрузить файл в Files
#   2. Для чистого старта без конфликтов можно выполнить:
#      /system reset-configuration no-defaults=yes skip-backup=yes run-after-reset=crs510_z3_holodilnik.rsc
#      Либо просто: /import crs510_z3_holodilnik.rsc
#      (скрипт идемпотентен: использует auto-mac=yes и сам чистит defconf ether1/192.168.88.1)
#   3. На CRS520-R1 и CRS520-R2 аплинк bond-crs510-z3 (qsfp28-3-1, mlag-id=4) уже заведён —
#      после подключения оптики MLAG LACP поднимется автоматически; на портах sfp28-1..8 включён edge=yes.
# ==============================================================================

# Задержка 3с на случай запуска через run-after-reset до полной инициализации портов
:delay 3s

# 1. Имя устройства, L2-режим ASIC (L3HW=no) и базовые настройки безопасности / NTP / DNS / SMB
/system identity set name=CRS510-Z3
/interface ethernet switch set [find where name="switch1"] l3-hw-offloading=no
/ip settings set tcp-syncookies=yes
/ip ssh set strong-crypto=yes
/ip smb set enabled=no
/tool bandwidth-server set enabled=no
/ip dns set servers=10.4.0.1
/system ntp client set enabled=yes
:if ([:len [/system ntp client servers find where address="10.4.0.2"]] = 0) do={ /system ntp client servers add address=10.4.0.2 comment="[СХЕМА] Сервер времени NTP (CRS520-R1)" }
:if ([:len [/system ntp client servers find where address="10.4.0.3"]] = 0) do={ /system ntp client servers add address=10.4.0.3 comment="[СХЕМА] Сервер времени NTP (CRS520-R2)" }
/system routerboard settings set enter-setup-on=delete-key

# 2. Списки интерфейсов (с комментариями)
/interface list
:if ([:len [find where name="WAN"]] = 0) do={ add name=WAN comment="[СХЕМА] Список внешних WAN-интерфейсов" } else={ set [find where name="WAN"] comment="[СХЕМА] Список внешних WAN-интерфейсов" }
:if ([:len [find where name="LAN"]] = 0) do={ add name=LAN comment="[СХЕМА] Список доверенных локальных VLAN и VRRP-шлюзов" } else={ set [find where name="LAN"] comment="[СХЕМА] Список доверенных локальных VLAN и VRRP-шлюзов" }
:if ([:len [find where name="OOB"]] = 0) do={ add name=OOB comment="[СХЕМА] Список портов внеполосного управления (ether1)" } else={ set [find where name="OOB"] comment="[СХЕМА] Список портов внеполосного управления (ether1)" }
:if ([:len [find where name="MGMT"]] = 0) do={ add name=MGMT comment="[СХЕМА] Список сетей управления коммутаторами (Management VLAN)" } else={ set [find where name="MGMT"] comment="[СХЕМА] Список сетей управления коммутаторами (Management VLAN)" }
/ip neighbor discovery-settings set discover-interface-list=LAN
/tool mac-server set allowed-interface-list=MGMT
/tool mac-server mac-winbox set allowed-interface-list=MGMT

# 3. Ограничение служб управления корпоративными подсетями
/ip service
set ftp disabled=yes
set telnet disabled=yes
set ssh available-from="192.168.88.0/24,10.1.0.0/24,10.1.64.0/24,10.1.136.0/24,10.1.144.0/24,10.2.0.0/24,10.2.24.0/24,10.3.0.0/24,10.3.24.0/24,10.4.0.0/24,10.4.24.0/24,10.5.0.0/24,10.5.24.0/24,10.6.0.0/24,10.6.24.0/24,10.7.0.0/24,10.7.24.0/24,10.8.0.0/24,10.8.24.0/24"
set www available-from="192.168.88.0/24,10.1.0.0/24,10.1.64.0/24,10.1.136.0/24,10.1.144.0/24,10.2.0.0/24,10.2.24.0/24,10.3.0.0/24,10.3.24.0/24,10.4.0.0/24,10.4.24.0/24,10.5.0.0/24,10.5.24.0/24,10.6.0.0/24,10.6.24.0/24,10.7.0.0/24,10.7.24.0/24,10.8.0.0/24,10.8.24.0/24"
set winbox available-from="192.168.88.0/24,10.1.0.0/24,10.1.64.0/24,10.1.136.0/24,10.1.144.0/24,10.2.0.0/24,10.2.24.0/24,10.3.0.0/24,10.3.24.0/24,10.4.0.0/24,10.4.24.0/24,10.5.0.0/24,10.5.24.0/24,10.6.0.0/24,10.6.24.0/24,10.7.0.0/24,10.7.24.0/24,10.8.0.0/24,10.8.24.0/24"
set api available-from="192.168.88.0/24,10.1.0.0/24,10.1.64.0/24,10.1.136.0/24,10.1.144.0/24,10.2.0.0/24,10.2.24.0/24,10.3.0.0/24,10.3.24.0/24,10.4.0.0/24,10.4.24.0/24,10.5.0.0/24,10.5.24.0/24,10.6.0.0/24,10.6.24.0/24,10.7.0.0/24,10.7.24.0/24,10.8.0.0/24,10.8.24.0/24"
set api-ssl available-from="192.168.88.0/24,10.1.0.0/24,10.1.64.0/24,10.1.136.0/24,10.1.144.0/24,10.2.0.0/24,10.2.24.0/24,10.3.0.0/24,10.3.24.0/24,10.4.0.0/24,10.4.24.0/24,10.5.0.0/24,10.5.24.0/24,10.6.0.0/24,10.6.24.0/24,10.7.0.0/24,10.7.24.0/24,10.8.0.0/24,10.8.24.0/24"

# 4. Физические порты и 100G аплинк LACP к ядру CRS520
# Очистка возможных defconf-привязок аплинков и ether1 перед пересборкой
:foreach iface in={"ether1";"qsfp28-1-1";"qsfp28-2-1"} do={
  :if ([:len [/interface bridge port find where interface=$iface]] > 0) do={ /interface bridge port remove [find where interface=$iface] }
}
:if ([:len [/ip address find where interface="bridge" and address="192.168.88.1/24"]] > 0) do={ /ip address remove [find where interface="bridge" and address="192.168.88.1/24"] }
/interface ethernet
set [ find default-name=ether1 ] comment="OOB Менеджмент (100M switch2)"
set [ find default-name=qsfp28-1-1 ] auto-negotiation=no speed=100G-baseSR4-LR4 fec-mode=fec91 l2mtu=9216 comment="LACP Active-Active к CRS520-R1"
set [ find default-name=qsfp28-1-2 ] l2mtu=9216
set [ find default-name=qsfp28-1-3 ] l2mtu=9216
set [ find default-name=qsfp28-1-4 ] l2mtu=9216
set [ find default-name=qsfp28-2-1 ] auto-negotiation=no speed=100G-baseSR4-LR4 fec-mode=fec91 l2mtu=9216 comment="LACP Active-Active к CRS520-R2"
set [ find default-name=qsfp28-2-2 ] l2mtu=9216
set [ find default-name=qsfp28-2-3 ] l2mtu=9216
set [ find default-name=qsfp28-2-4 ] l2mtu=9216
:for i from=1 to=8 do={ /interface ethernet set [ find default-name=("sfp28-" . $i) ] l2mtu=9216 }

# 5. Основной бридж (auto-mac=yes исключает конфликт MAC при клонировании!) и bond-core
:if ([:len [/interface bridge find where name="bridge"]] = 0) do={
  /interface bridge add name=bridge auto-mac=yes fast-forward=no igmp-snooping=yes vlan-filtering=no comment="Основной бридж (L2 VLAN)"
} else={
  /interface bridge set [find where name="bridge"] auto-mac=yes fast-forward=no igmp-snooping=yes comment="Основной бридж (L2 VLAN)"
}
:if ([:len [/interface bonding find where name="bond-core"]] = 0) do={
  /interface bonding add name=bond-core mode=802.3ad lacp-rate=1sec transmit-hash-policy=layer-3-and-4 mtu=9000 slaves=qsfp28-1-1,qsfp28-2-1 comment="Аплинк LACP к ядру CRS520 MLAG"
} else={
  /interface bonding set [find where name="bond-core"] mode=802.3ad lacp-rate=1sec transmit-hash-policy=layer-3-and-4 mtu=9000 slaves=qsfp28-1-1,qsfp28-2-1 comment="Аплинк LACP к ядру CRS520 MLAG"
}

# 6. Порты бриджа (транк bond-core + порты доступа sfp28-1..8 в режиме RSTP Edge)
:if ([:len [/interface bridge port find where interface="bond-core"]] = 0) do={
  /interface bridge port add bridge=bridge interface=bond-core frame-types=admit-only-vlan-tagged fast-leave=yes comment="[СХЕМА] Аплинк MLAG LACP 2x100G к ядру CRS520 (R1+R2)"
} else={
  /interface bridge port set [find where interface="bond-core"] bridge=bridge frame-types=admit-only-vlan-tagged fast-leave=yes comment="[СХЕМА] Аплинк MLAG LACP 2x100G к ядру CRS520 (R1+R2)"
}
:for i from=1 to=8 do={
  :local p ("sfp28-" . $i)
  :if ([:len [/interface bridge port find where interface=$p]] = 0) do={
    /interface bridge port add bridge=bridge interface=$p edge=yes fast-leave=yes comment=("[СХЕМА] Порт доступа 25G " . $p . " (Зона 3 Холодильник, RSTP Edge)")
  } else={
    /interface bridge port set [find where interface=$p] edge=yes fast-leave=yes comment=("[СХЕМА] Порт доступа 25G " . $p . " (Зона 3 Холодильник, RSTP Edge)")
  }
}

# 7. Таблица VLAN на бридже (включая все сквозные, ядро, зоны 1..7 и арендаторов зоны 3)
/interface bridge vlan
:if ([:len [find where vlan-ids=1001]] = 0) do={ add bridge=bridge vlan-ids=1001 tagged=bridge,bond-core comment="ЦОД: Менеджмент" }
:if ([:len [find where vlan-ids=1002]] = 0) do={ add bridge=bridge vlan-ids=1002 tagged=bond-core comment="ЦОД: Сервера (Prod Core)" }
:if ([:len [find where vlan-ids=1003]] = 0) do={ add bridge=bridge vlan-ids=1003 tagged=bond-core comment="ЦОД: IPMI / OOB" }
:if ([:len [find where vlan-ids=1004]] = 0) do={ add bridge=bridge vlan-ids=1004 tagged=bond-core comment="ЦОД: Гипервизоры (MTU 9000)" }
:if ([:len [find where vlan-ids=1005]] = 0) do={ add bridge=bridge vlan-ids=1005 tagged=bond-core comment="ЦОД: СХД (изолированный L2, MTU 9000)" }
:if ([:len [find where vlan-ids=1006]] = 0) do={ add bridge=bridge vlan-ids=1006 tagged=bond-core comment="ЦОД: Резервное копирование (MTU 9000)" }
:if ([:len [find where vlan-ids=1007]] = 0) do={ add bridge=bridge vlan-ids=1007 tagged=bond-core comment="ЦОД: Репликация СХД" }
:if ([:len [find where vlan-ids=1009]] = 0) do={ add bridge=bridge vlan-ids=1009 tagged=bond-core comment="ЦОД: Админ-ПК" }
:if ([:len [find where vlan-ids=1020]] = 0) do={ add bridge=bridge vlan-ids=1020 tagged=bond-core comment="ЦОД: Тестовые серверы (Test/Stage)" }
:if ([:len [find where vlan-ids=1021]] = 0) do={ add bridge=bridge vlan-ids=1021 tagged=bond-core comment="ЦОД: Разработка (Dev/CI-CD)" }
:if ([:len [find where vlan-ids=1030]] = 0) do={ add bridge=bridge vlan-ids=1030 tagged=bond-core comment="ЦОД: Инженерия (без WAN)" }
:if ([:len [find where vlan-ids=1050]] = 0) do={ add bridge=bridge vlan-ids=1050 tagged=bond-core comment="ЦОД: DMZ (строгий Firewall)" }
:if ([:len [find where vlan-ids=1051]] = 0) do={ add bridge=bridge vlan-ids=1051 tagged=bond-core comment="ЦОД: Мониторинг, логи, Jump" }
:if ([:len [find where vlan-ids=1052]] = 0) do={ add bridge=bridge vlan-ids=1052 tagged=bond-core comment="ЦОД: Пулы VPN" }
:if ([:len [find where vlan-ids=911]] = 0) do={ add bridge=bridge vlan-ids=911 tagged=bond-core comment="Wi-Fi: Сотрудники (корпоративный)" }
:if ([:len [find where vlan-ids=912]] = 0) do={ add bridge=bridge vlan-ids=912 tagged=bond-core comment="Wi-Fi: Ограниченный (ТСД)" }
:if ([:len [find where vlan-ids=919]] = 0) do={ add bridge=bridge vlan-ids=919 tagged=bond-core comment="Wi-Fi: Гостевой Standard" }
:if ([:len [find where vlan-ids=920]] = 0) do={ add bridge=bridge vlan-ids=920 tagged=bond-core comment="Wi-Fi: Гостевой VIP / Партнёры" }
:if ([:len [find where vlan-ids=101]] = 0) do={ add bridge=bridge vlan-ids=101 tagged=bond-core comment="З1 База: Менеджмент" }
:if ([:len [find where vlan-ids=102]] = 0) do={ add bridge=bridge vlan-ids=102 tagged=bond-core comment="З1 База: Сервера" }
:if ([:len [find where vlan-ids=103]] = 0) do={ add bridge=bridge vlan-ids=103 tagged=bond-core comment="З1 База: IPMI / OOB" }
:if ([:len [find where vlan-ids=105]] = 0) do={ add bridge=bridge vlan-ids=105 tagged=bond-core comment="З1 База: Админ-ПК" }
:if ([:len [find where vlan-ids=110]] = 0) do={ add bridge=bridge vlan-ids=110 tagged=bond-core comment="З1 База: ПК сотрудников" }
:if ([:len [find where vlan-ids=112]] = 0) do={ add bridge=bridge vlan-ids=112 tagged=bond-core comment="З1 База: Телефония (VoIP)" }
:if ([:len [find where vlan-ids=113]] = 0) do={ add bridge=bridge vlan-ids=113 tagged=bond-core comment="З1 База: Принтеры / МФУ" }
:if ([:len [find where vlan-ids=114]] = 0) do={ add bridge=bridge vlan-ids=114 tagged=bond-core comment="З1 База: TVip (IPTV)" }
:if ([:len [find where vlan-ids=120]] = 0) do={ add bridge=bridge vlan-ids=120 tagged=bond-core comment="З1 База: Тестовые серверы" }
:if ([:len [find where vlan-ids=121]] = 0) do={ add bridge=bridge vlan-ids=121 tagged=bond-core comment="З1 База: Тестовые ПК" }
:if ([:len [find where vlan-ids=130]] = 0) do={ add bridge=bridge vlan-ids=130 tagged=bond-core comment="З1 База: Камеры CCTV (без WAN)" }
:if ([:len [find where vlan-ids=131]] = 0) do={ add bridge=bridge vlan-ids=131 tagged=bond-core comment="З1 База: СКУД (без WAN)" }
:if ([:len [find where vlan-ids=132]] = 0) do={ add bridge=bridge vlan-ids=132 tagged=bond-core comment="З1 База: Холодильники / SCADA (без WAN)" }
:if ([:len [find where vlan-ids=201]] = 0) do={ add bridge=bridge vlan-ids=201 tagged=bond-core comment="З2 Офис: Менеджмент" }
:if ([:len [find where vlan-ids=202]] = 0) do={ add bridge=bridge vlan-ids=202 tagged=bond-core comment="З2 Офис: Сервера" }
:if ([:len [find where vlan-ids=203]] = 0) do={ add bridge=bridge vlan-ids=203 tagged=bond-core comment="З2 Офис: IPMI / OOB" }
:if ([:len [find where vlan-ids=205]] = 0) do={ add bridge=bridge vlan-ids=205 tagged=bond-core comment="З2 Офис: Админ-ПК" }
:if ([:len [find where vlan-ids=210]] = 0) do={ add bridge=bridge vlan-ids=210 tagged=bond-core comment="З2 Офис: ПК сотрудников" }
:if ([:len [find where vlan-ids=212]] = 0) do={ add bridge=bridge vlan-ids=212 tagged=bond-core comment="З2 Офис: Телефония (VoIP)" }
:if ([:len [find where vlan-ids=213]] = 0) do={ add bridge=bridge vlan-ids=213 tagged=bond-core comment="З2 Офис: Принтеры / МФУ" }
:if ([:len [find where vlan-ids=214]] = 0) do={ add bridge=bridge vlan-ids=214 tagged=bond-core comment="З2 Офис: TVip (IPTV)" }
:if ([:len [find where vlan-ids=220]] = 0) do={ add bridge=bridge vlan-ids=220 tagged=bond-core comment="З2 Офис: Тестовые серверы" }
:if ([:len [find where vlan-ids=221]] = 0) do={ add bridge=bridge vlan-ids=221 tagged=bond-core comment="З2 Офис: Тестовые ПК" }
:if ([:len [find where vlan-ids=230]] = 0) do={ add bridge=bridge vlan-ids=230 tagged=bond-core comment="З2 Офис: Камеры CCTV (без WAN)" }
:if ([:len [find where vlan-ids=231]] = 0) do={ add bridge=bridge vlan-ids=231 tagged=bond-core comment="З2 Офис: СКУД (без WAN)" }
:if ([:len [find where vlan-ids=232]] = 0) do={ add bridge=bridge vlan-ids=232 tagged=bond-core comment="З2 Офис: Холодильники / SCADA (без WAN)" }
:if ([:len [find where vlan-ids=301]] = 0) do={ add bridge=bridge vlan-ids=301 tagged=bridge,bond-core comment="З3 Холодильник: Менеджмент" }
:if ([:len [find where vlan-ids=302]] = 0) do={ add bridge=bridge vlan-ids=302 tagged=bond-core comment="З3 Холодильник: Сервера" }
:if ([:len [find where vlan-ids=303]] = 0) do={ add bridge=bridge vlan-ids=303 tagged=bond-core comment="З3 Холодильник: IPMI / OOB" }
:if ([:len [find where vlan-ids=305]] = 0) do={ add bridge=bridge vlan-ids=305 tagged=bond-core comment="З3 Холодильник: Админ-ПК" }
:if ([:len [find where vlan-ids=310]] = 0) do={ add bridge=bridge vlan-ids=310 tagged=bond-core comment="З3 Холодильник: ПК сотрудников" }
:if ([:len [find where vlan-ids=312]] = 0) do={ add bridge=bridge vlan-ids=312 tagged=bond-core comment="З3 Холодильник: Телефония (VoIP)" }
:if ([:len [find where vlan-ids=313]] = 0) do={ add bridge=bridge vlan-ids=313 tagged=bond-core comment="З3 Холодильник: Принтеры / МФУ" }
:if ([:len [find where vlan-ids=314]] = 0) do={ add bridge=bridge vlan-ids=314 tagged=bond-core comment="З3 Холодильник: TVip (IPTV)" }
:if ([:len [find where vlan-ids=320]] = 0) do={ add bridge=bridge vlan-ids=320 tagged=bond-core comment="З3 Холодильник: Тестовые серверы" }
:if ([:len [find where vlan-ids=321]] = 0) do={ add bridge=bridge vlan-ids=321 tagged=bond-core comment="З3 Холодильник: Тестовые ПК" }
:if ([:len [find where vlan-ids=330]] = 0) do={ add bridge=bridge vlan-ids=330 tagged=bond-core comment="З3 Холодильник: Камеры CCTV (без WAN)" }
:if ([:len [find where vlan-ids=331]] = 0) do={ add bridge=bridge vlan-ids=331 tagged=bond-core comment="З3 Холодильник: СКУД (без WAN)" }
:if ([:len [find where vlan-ids=332]] = 0) do={ add bridge=bridge vlan-ids=332 tagged=bond-core comment="З3 Холодильник: Холодильники / SCADA (без WAN)" }
:if ([:len [find where vlan-ids=401]] = 0) do={ add bridge=bridge vlan-ids=401 tagged=bond-core comment="З4 Сухой: Менеджмент" }
:if ([:len [find where vlan-ids=402]] = 0) do={ add bridge=bridge vlan-ids=402 tagged=bond-core comment="З4 Сухой: Сервера" }
:if ([:len [find where vlan-ids=403]] = 0) do={ add bridge=bridge vlan-ids=403 tagged=bond-core comment="З4 Сухой: IPMI / OOB" }
:if ([:len [find where vlan-ids=405]] = 0) do={ add bridge=bridge vlan-ids=405 tagged=bond-core comment="З4 Сухой: Админ-ПК" }
:if ([:len [find where vlan-ids=410]] = 0) do={ add bridge=bridge vlan-ids=410 tagged=bond-core comment="З4 Сухой: ПК сотрудников" }
:if ([:len [find where vlan-ids=412]] = 0) do={ add bridge=bridge vlan-ids=412 tagged=bond-core comment="З4 Сухой: Телефония (VoIP)" }
:if ([:len [find where vlan-ids=413]] = 0) do={ add bridge=bridge vlan-ids=413 tagged=bond-core comment="З4 Сухой: Принтеры / МФУ" }
:if ([:len [find where vlan-ids=414]] = 0) do={ add bridge=bridge vlan-ids=414 tagged=bond-core comment="З4 Сухой: TVip (IPTV)" }
:if ([:len [find where vlan-ids=420]] = 0) do={ add bridge=bridge vlan-ids=420 tagged=bond-core comment="З4 Сухой: Тестовые серверы" }
:if ([:len [find where vlan-ids=421]] = 0) do={ add bridge=bridge vlan-ids=421 tagged=bond-core comment="З4 Сухой: Тестовые ПК" }
:if ([:len [find where vlan-ids=430]] = 0) do={ add bridge=bridge vlan-ids=430 tagged=bond-core comment="З4 Сухой: Камеры CCTV (без WAN)" }
:if ([:len [find where vlan-ids=431]] = 0) do={ add bridge=bridge vlan-ids=431 tagged=bond-core comment="З4 Сухой: СКУД (без WAN)" }
:if ([:len [find where vlan-ids=432]] = 0) do={ add bridge=bridge vlan-ids=432 tagged=bond-core comment="З4 Сухой: Холодильники / SCADA (без WAN)" }
:if ([:len [find where vlan-ids=501]] = 0) do={ add bridge=bridge vlan-ids=501 tagged=bond-core comment="З5 Генезис: Менеджмент" }
:if ([:len [find where vlan-ids=502]] = 0) do={ add bridge=bridge vlan-ids=502 tagged=bond-core comment="З5 Генезис: Сервера" }
:if ([:len [find where vlan-ids=503]] = 0) do={ add bridge=bridge vlan-ids=503 tagged=bond-core comment="З5 Генезис: IPMI / OOB" }
:if ([:len [find where vlan-ids=505]] = 0) do={ add bridge=bridge vlan-ids=505 tagged=bond-core comment="З5 Генезис: Админ-ПК" }
:if ([:len [find where vlan-ids=510]] = 0) do={ add bridge=bridge vlan-ids=510 tagged=bond-core comment="З5 Генезис: ПК сотрудников" }
:if ([:len [find where vlan-ids=512]] = 0) do={ add bridge=bridge vlan-ids=512 tagged=bond-core comment="З5 Генезис: Телефония (VoIP)" }
:if ([:len [find where vlan-ids=513]] = 0) do={ add bridge=bridge vlan-ids=513 tagged=bond-core comment="З5 Генезис: Принтеры / МФУ" }
:if ([:len [find where vlan-ids=514]] = 0) do={ add bridge=bridge vlan-ids=514 tagged=bond-core comment="З5 Генезис: TVip (IPTV)" }
:if ([:len [find where vlan-ids=520]] = 0) do={ add bridge=bridge vlan-ids=520 tagged=bond-core comment="З5 Генезис: Тестовые серверы" }
:if ([:len [find where vlan-ids=521]] = 0) do={ add bridge=bridge vlan-ids=521 tagged=bond-core comment="З5 Генезис: Тестовые ПК" }
:if ([:len [find where vlan-ids=530]] = 0) do={ add bridge=bridge vlan-ids=530 tagged=bond-core comment="З5 Генезис: Камеры CCTV (без WAN)" }
:if ([:len [find where vlan-ids=531]] = 0) do={ add bridge=bridge vlan-ids=531 tagged=bond-core comment="З5 Генезис: СКУД (без WAN)" }
:if ([:len [find where vlan-ids=532]] = 0) do={ add bridge=bridge vlan-ids=532 tagged=bond-core comment="З5 Генезис: Холодильники / SCADA (без WAN)" }
:if ([:len [find where vlan-ids=601]] = 0) do={ add bridge=bridge vlan-ids=601 tagged=bond-core comment="З6 Снежана: Менеджмент" }
:if ([:len [find where vlan-ids=602]] = 0) do={ add bridge=bridge vlan-ids=602 tagged=bond-core comment="З6 Снежана: Сервера" }
:if ([:len [find where vlan-ids=603]] = 0) do={ add bridge=bridge vlan-ids=603 tagged=bond-core comment="З6 Снежана: IPMI / OOB" }
:if ([:len [find where vlan-ids=605]] = 0) do={ add bridge=bridge vlan-ids=605 tagged=bond-core comment="З6 Снежана: Админ-ПК" }
:if ([:len [find where vlan-ids=610]] = 0) do={ add bridge=bridge vlan-ids=610 tagged=bond-core comment="З6 Снежана: ПК сотрудников" }
:if ([:len [find where vlan-ids=612]] = 0) do={ add bridge=bridge vlan-ids=612 tagged=bond-core comment="З6 Снежана: Телефония (VoIP)" }
:if ([:len [find where vlan-ids=613]] = 0) do={ add bridge=bridge vlan-ids=613 tagged=bond-core comment="З6 Снежана: Принтеры / МФУ" }
:if ([:len [find where vlan-ids=614]] = 0) do={ add bridge=bridge vlan-ids=614 tagged=bond-core comment="З6 Снежана: TVip (IPTV)" }
:if ([:len [find where vlan-ids=620]] = 0) do={ add bridge=bridge vlan-ids=620 tagged=bond-core comment="З6 Снежана: Тестовые серверы" }
:if ([:len [find where vlan-ids=621]] = 0) do={ add bridge=bridge vlan-ids=621 tagged=bond-core comment="З6 Снежана: Тестовые ПК" }
:if ([:len [find where vlan-ids=630]] = 0) do={ add bridge=bridge vlan-ids=630 tagged=bond-core comment="З6 Снежана: Камеры CCTV (без WAN)" }
:if ([:len [find where vlan-ids=631]] = 0) do={ add bridge=bridge vlan-ids=631 tagged=bond-core comment="З6 Снежана: СКУД (без WAN)" }
:if ([:len [find where vlan-ids=632]] = 0) do={ add bridge=bridge vlan-ids=632 tagged=bond-core comment="З6 Снежана: Холодильники / SCADA (без WAN)" }
:if ([:len [find where vlan-ids=701]] = 0) do={ add bridge=bridge vlan-ids=701 tagged=bond-core comment="З7 Зебра: Менеджмент" }
:if ([:len [find where vlan-ids=702]] = 0) do={ add bridge=bridge vlan-ids=702 tagged=bond-core comment="З7 Зебра: Сервера" }
:if ([:len [find where vlan-ids=703]] = 0) do={ add bridge=bridge vlan-ids=703 tagged=bond-core comment="З7 Зебра: IPMI / OOB" }
:if ([:len [find where vlan-ids=705]] = 0) do={ add bridge=bridge vlan-ids=705 tagged=bond-core comment="З7 Зебра: Админ-ПК" }
:if ([:len [find where vlan-ids=710]] = 0) do={ add bridge=bridge vlan-ids=710 tagged=bond-core comment="З7 Зебра: ПК сотрудников" }
:if ([:len [find where vlan-ids=712]] = 0) do={ add bridge=bridge vlan-ids=712 tagged=bond-core comment="З7 Зебра: Телефония (VoIP)" }
:if ([:len [find where vlan-ids=713]] = 0) do={ add bridge=bridge vlan-ids=713 tagged=bond-core comment="З7 Зебра: Принтеры / МФУ" }
:if ([:len [find where vlan-ids=714]] = 0) do={ add bridge=bridge vlan-ids=714 tagged=bond-core comment="З7 Зебра: TVip (IPTV)" }
:if ([:len [find where vlan-ids=720]] = 0) do={ add bridge=bridge vlan-ids=720 tagged=bond-core comment="З7 Зебра: Тестовые серверы" }
:if ([:len [find where vlan-ids=721]] = 0) do={ add bridge=bridge vlan-ids=721 tagged=bond-core comment="З7 Зебра: Тестовые ПК" }
:if ([:len [find where vlan-ids=730]] = 0) do={ add bridge=bridge vlan-ids=730 tagged=bond-core comment="З7 Зебра: Камеры CCTV (без WAN)" }
:if ([:len [find where vlan-ids=731]] = 0) do={ add bridge=bridge vlan-ids=731 tagged=bond-core comment="З7 Зебра: СКУД (без WAN)" }
:if ([:len [find where vlan-ids=732]] = 0) do={ add bridge=bridge vlan-ids=732 tagged=bond-core comment="З7 Зебра: Холодильники / SCADA (без WAN)" }
:if ([:len [find where vlan-ids=381]] = 0) do={ add bridge=bridge vlan-ids=381 tagged=bond-core comment="З3 Холодильник: Арендатор 1 (только WAN)" }
:if ([:len [find where vlan-ids=382]] = 0) do={ add bridge=bridge vlan-ids=382 tagged=bond-core comment="З3 Холодильник: Арендатор 2 (только WAN)" }
:if ([:len [find where vlan-ids=383]] = 0) do={ add bridge=bridge vlan-ids=383 tagged=bond-core comment="З3 Холодильник: Арендатор 3 (только WAN)" }
:if ([:len [find where vlan-ids=384]] = 0) do={ add bridge=bridge vlan-ids=384 tagged=bond-core comment="З3 Холодильник: Арендатор 4 (только WAN)" }
:if ([:len [find where vlan-ids=385]] = 0) do={ add bridge=bridge vlan-ids=385 tagged=bond-core comment="З3 Холодильник: Арендатор 5 (только WAN)" }
:if ([:len [find where vlan-ids=386]] = 0) do={ add bridge=bridge vlan-ids=386 tagged=bond-core comment="З3 Холодильник: Арендатор 6 (только WAN)" }
:if ([:len [find where vlan-ids=387]] = 0) do={ add bridge=bridge vlan-ids=387 tagged=bond-core comment="З3 Холодильник: Арендатор 7 (только WAN)" }
:if ([:len [find where vlan-ids=388]] = 0) do={ add bridge=bridge vlan-ids=388 tagged=bond-core comment="З3 Холодильник: Арендатор 8 (только WAN)" }
:if ([:len [find where vlan-ids=389]] = 0) do={ add bridge=bridge vlan-ids=389 tagged=bond-core comment="З3 Холодильник: Арендатор 9 (только WAN)" }
:if ([:len [find where vlan-ids=390]] = 0) do={ add bridge=bridge vlan-ids=390 tagged=bond-core comment="З3 Холодильник: Арендатор 10 (только WAN)" }
/interface bridge set [find where name="bridge"] vlan-filtering=yes

# 8. L3 Management SVI, OOB IP, DHCP-клиент и списки доступа
:if ([:len [/interface vlan find where name="vlan-301"]] = 0) do={
  /interface vlan add name=vlan-301 vlan-id=301 interface=bridge comment="З3 Холодильник: Менеджмент SVI"
} else={
  /interface vlan set [find where name="vlan-301"] vlan-id=301 interface=bridge comment="З3 Холодильник: Менеджмент SVI"
}
:if ([:len [/ip address find where interface="ether1"]] = 0) do={
  /ip address add address=192.168.88.5/24 interface=ether1 comment="[СХЕМА] OOB Менеджмент (CRS510-Z3)"
} else={
  /ip address set [find where interface="ether1"] address=192.168.88.5/24 comment="[СХЕМА] OOB Менеджмент (CRS510-Z3)"
}
/ip dhcp-client
:if ([:len [find where interface="bridge"]] > 0) do={ remove [find where interface="bridge"] }
:if ([:len [find where interface="vlan-301"]] > 0) do={
  set [find where interface="vlan-301"] add-default-route=yes use-peer-dns=yes use-peer-ntp=yes disabled=no comment="[СХЕМА] DHCP-клиент управления CRS510-Z3 (VLAN 301)"
} else={
  :if ([:len [find where name="client1"]] > 0) do={
    set [find where name="client1"] interface=vlan-301 add-default-route=yes use-peer-dns=yes use-peer-ntp=yes disabled=no comment="[СХЕМА] DHCP-клиент управления CRS510-Z3 (VLAN 301)"
  } else={
    add name=client1 interface=vlan-301 add-default-route=yes use-peer-dns=yes use-peer-ntp=yes disabled=no comment="[СХЕМА] DHCP-клиент управления CRS510-Z3 (VLAN 301)"
  }
}
/interface list member
:if ([:len [find where interface="ether1" and list="OOB"]] = 0) do={ add interface=ether1 list=OOB comment="[СХЕМА] OOB Менеджмент" }
:if ([:len [find where interface="ether1" and list="LAN"]] = 0) do={ add interface=ether1 list=LAN comment="[СХЕМА] OOB доверенный" }
:if ([:len [find where interface="vlan-301" and list="LAN"]] = 0) do={ add interface=vlan-301 list=LAN comment="[СХЕМА] SVI управления Холодильник" }
:if ([:len [find where interface="ether1" and list="MGMT"]] = 0) do={ add interface=ether1 list=MGMT comment="[СХЕМА] OOB управление" }
:if ([:len [find where interface="vlan-301" and list="MGMT"]] = 0) do={ add interface=vlan-301 list=MGMT comment="[СХЕМА] SVI управления Холодильник" }

# 9. Firewall (Filter + RAW) для защиты плоскости управления коммутатором
/ip firewall filter
:if ([:len [find where comment~"CRS510-Z3:"]] = 0 and [:len [find where comment~"Вход: разрешить управление через OOB"]] = 0) do={
  add action=accept chain=input connection-state=established,related,untracked comment="[СХЕМА] Вход: разрешить установленные и связанные соединения (established,related,untracked)"
  add action=drop chain=input connection-state=invalid comment="[СХЕМА] Вход: отбросить некорректные пакеты (invalid)"
  add action=drop chain=input src-address-list=PORT_SCANNERS comment="[СХЕМА] Вход: блокировать обнаруженных сканнеров портов"
  add action=drop chain=input src-address-list=BRUTEFORCE_BLACKLIST comment="[СХЕМА] Вход: блокировать источники подбора паролей"
  add action=accept chain=input in-interface-list=LAN protocol=icmp limit=50,100:packet comment="[СХЕМА] Вход: разрешить ICMP (ping) из LAN с ограничением частоты"
  add action=drop chain=input protocol=icmp comment="[СХЕМА] Вход: отбросить лишний ICMP (флуд / не из LAN)"
  add action=accept chain=input in-interface-list=MGMT comment="[СХЕМА] Вход: разрешить управление через OOB и VLAN 301"
  add action=add-src-to-address-list address-list=PORT_SCANNERS address-list-timeout=15m chain=input connection-state=new in-interface-list=!OOB protocol=tcp psd=35,3s,3,1 comment="[СХЕМА] Вход: детектор сканирования портов (не OOB, PSD -> бан 15м)"
  add action=drop chain=input in-interface-list=!LAN comment="[СХЕМА] Вход: блокировать трафик не из LAN"
  add action=drop chain=input comment="[СХЕМА] Вход: блокировать остальной доступ к L2-коммутатору"
  add action=drop chain=forward connection-nat-state=!dstnat connection-state=new in-interface-list=WAN comment="[СХЕМА] Блокировать неинициированный входящий трафик из WAN (кроме dstnat)"
}
:foreach f in=[find where chain="input" and address-list="PORT_SCANNERS"] do={ set $f address-list-timeout=15m in-interface-list=!OOB psd=35,3s,3,1 }
/ip firewall raw
:if ([:len [find where comment~"RAW: блокировать обнаруженных"]] = 0) do={
  add action=drop chain=prerouting src-address-list=PORT_SCANNERS comment="[СХЕМА] RAW: блокировать обнаруженных сканнеров портов до Conntrack"
  add action=drop chain=prerouting src-address-list=BRUTEFORCE_BLACKLIST comment="[СХЕМА] RAW: блокировать источники подбора паролей (brute-force) до Conntrack"
  add action=drop chain=prerouting protocol=tcp tcp-flags=fin,syn comment="[СХЕМА] RAW: отбросить аномальный TCP SYN+FIN скан"
  add action=drop chain=prerouting protocol=tcp tcp-flags=syn,rst comment="[СХЕМА] RAW: отбросить аномальный TCP SYN+RST скан"
  add action=drop chain=prerouting protocol=tcp tcp-flags=fin,psh,urg,!syn,!rst,!ack comment="[СХЕМА] RAW: отбросить XMAS-скан (FIN+PSH+URG)"
  add action=drop chain=prerouting protocol=tcp tcp-flags=!fin,!syn,!rst,!psh,!ack,!urg comment="[СХЕМА] RAW: отбросить NULL-скан (без TCP-флагов)"
  add action=drop chain=prerouting protocol=tcp tcp-flags=fin,!ack comment="[СХЕМА] RAW: отбросить FIN-скан без ACK"
  add action=drop chain=prerouting protocol=icmp fragment=yes comment="[СХЕМА] RAW: отбросить фрагментированные ICMP-пакеты"
}

# 10. Аппаратные ASIC ACL-правила изоляции арендаторов (VLAN 381..390) и Гостевого Wi-Fi (VLAN 919)
/interface ethernet switch rule
:if ([:len [find where vlan-id=381]] = 0) do={
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=381 mac-protocol=ip dst-address=10.4.160.0/255.255.255.0 comment="[СХЕМА] ASIC ACL VLAN 381: разрешить свою подсеть и шлюз"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=381 mac-protocol=ip protocol=udp dst-port=67 comment="[СХЕМА] ASIC ACL VLAN 381: разрешить DHCP"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=381 mac-protocol=ip dst-address=10.0.0.0/255.0.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 381: блок 10.0.0.0/8 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=381 mac-protocol=ip dst-address=172.16.0.0/255.240.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 381: блок 172.16.0.0/12 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=381 mac-protocol=ip dst-address=192.168.0.0/255.255.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 381: блок 192.168.0.0/16 в чипе"
}
:if ([:len [find where vlan-id=382]] = 0) do={
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=382 mac-protocol=ip dst-address=10.4.168.0/255.255.255.0 comment="[СХЕМА] ASIC ACL VLAN 382: разрешить свою подсеть и шлюз"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=382 mac-protocol=ip protocol=udp dst-port=67 comment="[СХЕМА] ASIC ACL VLAN 382: разрешить DHCP"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=382 mac-protocol=ip dst-address=10.0.0.0/255.0.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 382: блок 10.0.0.0/8 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=382 mac-protocol=ip dst-address=172.16.0.0/255.240.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 382: блок 172.16.0.0/12 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=382 mac-protocol=ip dst-address=192.168.0.0/255.255.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 382: блок 192.168.0.0/16 в чипе"
}
:if ([:len [find where vlan-id=383]] = 0) do={
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=383 mac-protocol=ip dst-address=10.4.176.0/255.255.255.0 comment="[СХЕМА] ASIC ACL VLAN 383: разрешить свою подсеть и шлюз"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=383 mac-protocol=ip protocol=udp dst-port=67 comment="[СХЕМА] ASIC ACL VLAN 383: разрешить DHCP"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=383 mac-protocol=ip dst-address=10.0.0.0/255.0.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 383: блок 10.0.0.0/8 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=383 mac-protocol=ip dst-address=172.16.0.0/255.240.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 383: блок 172.16.0.0/12 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=383 mac-protocol=ip dst-address=192.168.0.0/255.255.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 383: блок 192.168.0.0/16 в чипе"
}
:if ([:len [find where vlan-id=384]] = 0) do={
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=384 mac-protocol=ip dst-address=10.4.184.0/255.255.255.0 comment="[СХЕМА] ASIC ACL VLAN 384: разрешить свою подсеть и шлюз"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=384 mac-protocol=ip protocol=udp dst-port=67 comment="[СХЕМА] ASIC ACL VLAN 384: разрешить DHCP"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=384 mac-protocol=ip dst-address=10.0.0.0/255.0.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 384: блок 10.0.0.0/8 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=384 mac-protocol=ip dst-address=172.16.0.0/255.240.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 384: блок 172.16.0.0/12 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=384 mac-protocol=ip dst-address=192.168.0.0/255.255.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 384: блок 192.168.0.0/16 в чипе"
}
:if ([:len [find where vlan-id=385]] = 0) do={
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=385 mac-protocol=ip dst-address=10.4.192.0/255.255.255.0 comment="[СХЕМА] ASIC ACL VLAN 385: разрешить свою подсеть и шлюз"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=385 mac-protocol=ip protocol=udp dst-port=67 comment="[СХЕМА] ASIC ACL VLAN 385: разрешить DHCP"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=385 mac-protocol=ip dst-address=10.0.0.0/255.0.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 385: блок 10.0.0.0/8 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=385 mac-protocol=ip dst-address=172.16.0.0/255.240.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 385: блок 172.16.0.0/12 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=385 mac-protocol=ip dst-address=192.168.0.0/255.255.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 385: блок 192.168.0.0/16 в чипе"
}
:if ([:len [find where vlan-id=386]] = 0) do={
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=386 mac-protocol=ip dst-address=10.4.200.0/255.255.255.0 comment="[СХЕМА] ASIC ACL VLAN 386: разрешить свою подсеть и шлюз"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=386 mac-protocol=ip protocol=udp dst-port=67 comment="[СХЕМА] ASIC ACL VLAN 386: разрешить DHCP"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=386 mac-protocol=ip dst-address=10.0.0.0/255.0.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 386: блок 10.0.0.0/8 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=386 mac-protocol=ip dst-address=172.16.0.0/255.240.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 386: блок 172.16.0.0/12 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=386 mac-protocol=ip dst-address=192.168.0.0/255.255.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 386: блок 192.168.0.0/16 в чипе"
}
:if ([:len [find where vlan-id=387]] = 0) do={
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=387 mac-protocol=ip dst-address=10.4.208.0/255.255.255.0 comment="[СХЕМА] ASIC ACL VLAN 387: разрешить свою подсеть и шлюз"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=387 mac-protocol=ip protocol=udp dst-port=67 comment="[СХЕМА] ASIC ACL VLAN 387: разрешить DHCP"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=387 mac-protocol=ip dst-address=10.0.0.0/255.0.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 387: блок 10.0.0.0/8 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=387 mac-protocol=ip dst-address=172.16.0.0/255.240.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 387: блок 172.16.0.0/12 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=387 mac-protocol=ip dst-address=192.168.0.0/255.255.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 387: блок 192.168.0.0/16 в чипе"
}
:if ([:len [find where vlan-id=388]] = 0) do={
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=388 mac-protocol=ip dst-address=10.4.216.0/255.255.255.0 comment="[СХЕМА] ASIC ACL VLAN 388: разрешить свою подсеть и шлюз"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=388 mac-protocol=ip protocol=udp dst-port=67 comment="[СХЕМА] ASIC ACL VLAN 388: разрешить DHCP"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=388 mac-protocol=ip dst-address=10.0.0.0/255.0.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 388: блок 10.0.0.0/8 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=388 mac-protocol=ip dst-address=172.16.0.0/255.240.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 388: блок 172.16.0.0/12 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=388 mac-protocol=ip dst-address=192.168.0.0/255.255.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 388: блок 192.168.0.0/16 в чипе"
}
:if ([:len [find where vlan-id=389]] = 0) do={
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=389 mac-protocol=ip dst-address=10.4.224.0/255.255.255.0 comment="[СХЕМА] ASIC ACL VLAN 389: разрешить свою подсеть и шлюз"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=389 mac-protocol=ip protocol=udp dst-port=67 comment="[СХЕМА] ASIC ACL VLAN 389: разрешить DHCP"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=389 mac-protocol=ip dst-address=10.0.0.0/255.0.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 389: блок 10.0.0.0/8 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=389 mac-protocol=ip dst-address=172.16.0.0/255.240.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 389: блок 172.16.0.0/12 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=389 mac-protocol=ip dst-address=192.168.0.0/255.255.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 389: блок 192.168.0.0/16 в чипе"
}
:if ([:len [find where vlan-id=390]] = 0) do={
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=390 mac-protocol=ip dst-address=10.4.232.0/255.255.255.0 comment="[СХЕМА] ASIC ACL VLAN 390: разрешить свою подсеть и шлюз"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=390 mac-protocol=ip protocol=udp dst-port=67 comment="[СХЕМА] ASIC ACL VLAN 390: разрешить DHCP"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=390 mac-protocol=ip dst-address=10.0.0.0/255.0.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 390: блок 10.0.0.0/8 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=390 mac-protocol=ip dst-address=172.16.0.0/255.240.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 390: блок 172.16.0.0/12 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=390 mac-protocol=ip dst-address=192.168.0.0/255.255.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 390: блок 192.168.0.0/16 в чипе"
}
:if ([:len [find where vlan-id=919]] = 0) do={
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=919 mac-protocol=ip dst-address=10.9.64.0/255.255.254.0 comment="[СХЕМА] ASIC ACL VLAN 919: разрешить свою подсеть и шлюз"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=919 mac-protocol=ip protocol=udp dst-port=67 comment="[СХЕМА] ASIC ACL VLAN 919: разрешить DHCP"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=919 mac-protocol=ip dst-address=10.0.0.0/255.0.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 919: блок 10.0.0.0/8 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=919 mac-protocol=ip dst-address=172.16.0.0/255.240.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 919: блок 172.16.0.0/12 в чипе"
  add switch=switch1 ports=sfp28-1,sfp28-2,sfp28-3,sfp28-4,sfp28-5,sfp28-6,sfp28-7,sfp28-8 vlan-id=919 mac-protocol=ip dst-address=192.168.0.0/255.255.0.0 new-dst-ports="" comment="[СХЕМА] ASIC ACL VLAN 919: блок 192.168.0.0/16 в чипе"
}

# 11. Логирование на Syslog (10.1.136.10 в VLAN 1051) и еженедельный автобэкап .rsc/.backup
/system logging action
:if ([:len [find where name="syslog1051"]] = 0) do={ add name=syslog1051 target=remote remote=10.1.136.10 remote-log-format=syslog syslog-facility=local0 comment="[СХЕМА] Отправка системных логов на Syslog ЦОД (VLAN 1051)" }
:if ([:len [find where name="mcpdisk"]] = 0) do={ add name=mcpdisk target=disk disk-file-name=mcpaudit disk-file-count=3 comment="[MCP-LOG] Выделенный лог аудита действий MCP на диске" }
/system logging
:if ([:len [find where action="mcpdisk"]] = 0) do={
  add action=mcpdisk topics=info,!account regex="by [a-z-]+:mcp(@|/| |\$)|\\[MCP\\]" comment="[MCP-LOG] Изменения конфигурации и маркеры [MCP]"
  add action=mcpdisk topics=warning regex="(^|[^a-zA-Z0-9_-])mcp([^a-zA-Z0-9_-]|\$)|\\[MCP\\]" comment="[MCP-LOG] Предупреждения MCP"
  add action=mcpdisk topics=error regex="(^|[^a-zA-Z0-9_-])mcp([^a-zA-Z0-9_-]|\$)|\\[MCP\\]" comment="[MCP-LOG] Ошибки MCP и отказы авторизации"
}
:if ([:len [find where action="syslog1051"]] = 0) do={
  add action=syslog1051 topics=info comment="[СХЕМА] Syslog (VLAN 1051): информационные события"
  add action=syslog1051 topics=warning comment="[СХЕМА] Syslog (VLAN 1051): предупреждения"
  add action=syslog1051 topics=error comment="[СХЕМА] Syslog (VLAN 1051): ошибки"
  add action=syslog1051 topics=critical comment="[СХЕМА] Syslog (VLAN 1051): критические события"
}
/system script
:if ([:len [find where name="backup-rsc-export"]] = 0) do={
  add name=backup-rsc-export dont-require-permissions=no policy=read,write,test,sensitive comment="[СХЕМА] Экспорт резервной конфигурации .rsc и .backup для ЦОД" source=":local sysName [/system identity get name];\n/export show-sensitive file=(\"backup-\" . \$sysName);\n/system backup save name=(\"backup-\" . \$sysName);\n:log info (\"Автобэкап: сохранены файлы backup-\" . \$sysName . \".rsc и .backup\");"
}
/system scheduler
:if ([:len [find where name="sched-backup-rsc"]] = 0) do={
  add name=sched-backup-rsc interval=1w start-time=03:10:00 on-event="/system script run backup-rsc-export" policy=ftp,reboot,read,write,policy,test,password,sniff,sensitive,romon comment="[СХЕМА] Еженедельный автоэкспорт .rsc и .backup конфигурации"
}

:put "DONE_CRS510-Z3_CONFIGURED"
