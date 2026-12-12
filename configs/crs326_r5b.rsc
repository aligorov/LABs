# ==============================================================================
# Конфиг ToR-коммутатора ЦОД CRS326-24S+2Q+ — CRS326-R5B (Шкаф 5 ЦОД, плечо B)
# Целевая версия RouterOS: 7.26rc2 / 7.26+
#
# Параметры узла:
#   Identity       : CRS326-R5B
#   Management VLAN: 1001 (vlan-1001, DHCP-клиент -> пул 10.1.0.50..249 на CRS520)
#   Шлюз / DNS / NTP: 10.1.0.1 (VIP) / NTP 10.1.0.2, 10.1.0.3
#   OOB (ether1)   : 192.168.88.20/24 (вне бриджа, 100M switch2)
#   Аплинк к ядру  : bond-core (qsfpplus1-1 40G -> CRS520-R2 qsfp28-12-1, mlag-id=1, MTU 9000)
#   MLAG Peer ISL  : bond-isl (qsfpplus2-1 40G <-> CRS326-R5A qsfpplus2-1, mlag-priority=20, MTU 9000)
#   Серверные порты: sfp-sfpplus1..24 (10G SFP+, edge=yes, l2mtu=9216, для LACP серверов добавлять bonding с mlag-id)
#   VLAN в транке  : только ЦОД 1001..1052 (на ядре CRS520 = bond-rack5, mlag-id=13)
#
# Применение:
#   /import crs326_r5b.rsc   (или run-after-reset после reset-configuration no-defaults=yes)
# ==============================================================================

:delay 3s

# 1. Имя устройства, L2-режим ASIC (L3HW=no) и базовые настройки безопасности / NTP / DNS / SMB
/system identity set name=CRS326-R5B
/interface ethernet switch set [find where name="switch1"] l3-hw-offloading=no
/ip settings set tcp-syncookies=yes
/ip ssh set strong-crypto=yes
/ip smb set enabled=no
/tool bandwidth-server set enabled=no
/ip dns set servers=10.1.0.1
/system ntp client set enabled=yes
:if ([:len [/system ntp client servers find where address="10.1.0.2"]] = 0) do={ /system ntp client servers add address=10.1.0.2 comment="[СХЕМА] Сервер времени NTP (CRS520-R1)" }
:if ([:len [/system ntp client servers find where address="10.1.0.3"]] = 0) do={ /system ntp client servers add address=10.1.0.3 comment="[СХЕМА] Сервер времени NTP (CRS520-R2)" }
/system routerboard settings set enter-setup-on=delete-key

# 2. Списки интерфейсов и ограничения обнаружения
/interface list
:if ([:len [find where name="WAN"]] = 0) do={ add name=WAN comment="[СХЕМА] Список внешних WAN-интерфейсов" } else={ set [find where name="WAN"] comment="[СХЕМА] Список внешних WAN-интерфейсов" }
:if ([:len [find where name="LAN"]] = 0) do={ add name=LAN comment="[СХЕМА] Список доверенных локальных VLAN и OOB" } else={ set [find where name="LAN"] comment="[СХЕМА] Список доверенных локальных VLAN и OOB" }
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

# 4. Очистка defconf-привязок и настройка физических портов (40G QSFP+ и 24x10G SFP+, Jumbo l2mtu=9216)
:foreach iface in={"ether1";"qsfpplus1-1";"qsfpplus1-2";"qsfpplus1-3";"qsfpplus1-4";"qsfpplus2-1";"qsfpplus2-2";"qsfpplus2-3";"qsfpplus2-4"} do={
  :if ([:len [/interface bridge port find where interface=$iface]] > 0) do={ /interface bridge port remove [find where interface=$iface] }
}
:if ([:len [/ip address find where interface="bridge"]] > 0) do={ /ip address remove [find where interface="bridge"] }
/interface ethernet
set [find default-name=ether1] comment="[СХЕМА] OOB Менеджмент (CRS326-R5B, 100M switch2)"
set [find default-name=qsfpplus1-1] auto-negotiation=yes l2mtu=9216 comment="[СХЕМА] Аплинк 40G к CRS520-R2 (qsfp28-12-1)"
set [find default-name=qsfpplus2-1] auto-negotiation=yes l2mtu=9216 comment="[СХЕМА] Межкоммутаторный канал MLAG ISL 40G <-> CRS326-R5A"
:for i from=1 to=24 do={ set [find default-name=("sfp-sfpplus" . $i)] l2mtu=9216 }

# 5. Бонды MLAG: bond-isl (40G <-> сосед в шкафу) и bond-core (40G -> ядро CRS520, mlag-id=1)
/interface bonding
:if ([:len [find where name="bond-isl"]] = 0) do={
  add name=bond-isl mode=802.3ad lacp-rate=1sec transmit-hash-policy=layer-3-and-4 mtu=9000 slaves=qsfpplus2-1 comment="[СХЕМА] Канал MLAG ISL 40G CRS326-R5B<->CRS326-R5A"
} else={
  set [find where name="bond-isl"] mode=802.3ad lacp-rate=1sec transmit-hash-policy=layer-3-and-4 mtu=9000 slaves=qsfpplus2-1 comment="[СХЕМА] Канал MLAG ISL 40G CRS326-R5B<->CRS326-R5A"
}
:if ([:len [find where name="bond-core"]] = 0) do={
  add name=bond-core mode=802.3ad lacp-rate=1sec transmit-hash-policy=layer-3-and-4 mtu=9000 mlag-id=1 slaves=qsfpplus1-1 comment="[СХЕМА] Аплинк MLAG LACP 40G к ядру CRS520 (mlag-id=1)"
} else={
  set [find where name="bond-core"] mode=802.3ad lacp-rate=1sec transmit-hash-policy=layer-3-and-4 mtu=9000 mlag-id=1 slaves=qsfpplus1-1 comment="[СХЕМА] Аплинк MLAG LACP 40G к ядру CRS520 (mlag-id=1)"
}

# 6. Основной бридж (уникальный MAC с sfp-sfpplus1 + RSTP priority=0x8000 ниже ядра 0x1000) и порты
:local swMac [/interface ethernet get [find where default-name="sfp-sfpplus1"] orig-mac-address];
/interface bridge
:if ([:len [find where name="bridge"]] = 0) do={
  add name=bridge admin-mac=$swMac auto-mac=no priority=0x8000 fast-forward=no igmp-snooping=yes vlan-filtering=no comment="[СХЕМА] Основной бридж CRS326-R5B (Шкаф 5 ЦОД, L2 VLAN + MLAG)"
} else={
  set [find where name="bridge"] admin-mac=$swMac auto-mac=no priority=0x8000 fast-forward=no igmp-snooping=yes comment="[СХЕМА] Основной бридж CRS326-R5B (Шкаф 5 ЦОД, L2 VLAN + MLAG)"
}
/interface bridge port
:if ([:len [find where interface="bond-isl"]] = 0) do={
  add bridge=bridge interface=bond-isl frame-types=admit-only-vlan-tagged ingress-filtering=yes comment="[СХЕМА] Порт MLAG ISL 40G <-> CRS326-R5A"
} else={
  set [find where interface="bond-isl"] bridge=bridge frame-types=admit-only-vlan-tagged ingress-filtering=yes comment="[СХЕМА] Порт MLAG ISL 40G <-> CRS326-R5A"
}
:if ([:len [find where interface="bond-core"]] = 0) do={
  add bridge=bridge interface=bond-core frame-types=admit-only-vlan-tagged ingress-filtering=yes fast-leave=yes comment="[СХЕМА] Транк MLAG LACP 40G к ядру CRS520"
} else={
  set [find where interface="bond-core"] bridge=bridge frame-types=admit-only-vlan-tagged ingress-filtering=yes fast-leave=yes comment="[СХЕМА] Транк MLAG LACP 40G к ядру CRS520"
}
:for i from=1 to=24 do={
  :local p ("sfp-sfpplus" . $i)
  :if ([:len [find where interface=$p]] = 0) do={
    add bridge=bridge interface=$p edge=yes fast-leave=yes comment=("[СХЕМА] Серверный порт 10G " . $p . " (Шкаф 5 ЦОД, RSTP Edge)")
  } else={
    set [find where interface=$p] edge=yes fast-leave=yes comment=("[СХЕМА] Серверный порт 10G " . $p . " (Шкаф 5 ЦОД, RSTP Edge)")
  }
}
/interface bridge set [find where name="bridge"] mlag-peer-port=bond-isl mlag-priority=20

# 7. Таблица VLAN на бридже (только 14 сегментов ЦОД, все тегированы на bond-isl и bond-core)
/interface bridge vlan
:if ([:len [find where vlan-ids=1001]] = 0) do={ add bridge=bridge vlan-ids=1001 tagged=bridge,bond-isl,bond-core comment="ЦОД: Менеджмент" }
:if ([:len [find where vlan-ids=1002]] = 0) do={ add bridge=bridge vlan-ids=1002 tagged=bond-isl,bond-core comment="ЦОД: Сервера (Prod Core)" }
:if ([:len [find where vlan-ids=1003]] = 0) do={ add bridge=bridge vlan-ids=1003 tagged=bond-isl,bond-core comment="ЦОД: IPMI / OOB" }
:if ([:len [find where vlan-ids=1004]] = 0) do={ add bridge=bridge vlan-ids=1004 tagged=bond-isl,bond-core comment="ЦОД: Гипервизоры (MTU 9000)" }
:if ([:len [find where vlan-ids=1005]] = 0) do={ add bridge=bridge vlan-ids=1005 tagged=bond-isl,bond-core comment="ЦОД: СХД (изолированный L2, MTU 9000)" }
:if ([:len [find where vlan-ids=1006]] = 0) do={ add bridge=bridge vlan-ids=1006 tagged=bond-isl,bond-core comment="ЦОД: Резервное копирование (MTU 9000)" }
:if ([:len [find where vlan-ids=1007]] = 0) do={ add bridge=bridge vlan-ids=1007 tagged=bond-isl,bond-core comment="ЦОД: Репликация СХД" }
:if ([:len [find where vlan-ids=1009]] = 0) do={ add bridge=bridge vlan-ids=1009 tagged=bond-isl,bond-core comment="ЦОД: Админ-ПК" }
:if ([:len [find where vlan-ids=1020]] = 0) do={ add bridge=bridge vlan-ids=1020 tagged=bond-isl,bond-core comment="ЦОД: Тестовые серверы (Test/Stage)" }
:if ([:len [find where vlan-ids=1021]] = 0) do={ add bridge=bridge vlan-ids=1021 tagged=bond-isl,bond-core comment="ЦОД: Разработка (Dev/CI-CD)" }
:if ([:len [find where vlan-ids=1030]] = 0) do={ add bridge=bridge vlan-ids=1030 tagged=bond-isl,bond-core comment="ЦОД: Инженерия (без WAN)" }
:if ([:len [find where vlan-ids=1050]] = 0) do={ add bridge=bridge vlan-ids=1050 tagged=bond-isl,bond-core comment="ЦОД: DMZ (строгий Firewall)" }
:if ([:len [find where vlan-ids=1051]] = 0) do={ add bridge=bridge vlan-ids=1051 tagged=bond-isl,bond-core comment="ЦОД: Мониторинг, логи, Jump" }
:if ([:len [find where vlan-ids=1052]] = 0) do={ add bridge=bridge vlan-ids=1052 tagged=bond-isl,bond-core comment="ЦОД: Пулы VPN" }
/interface bridge set [find where name="bridge"] vlan-filtering=yes

# 8. L3 Management SVI (VLAN 1001), OOB IP, DHCP-клиент и списки доступа
:if ([:len [/interface vlan find where name="vlan-1001"]] = 0) do={
  /interface vlan add name=vlan-1001 vlan-id=1001 interface=bridge comment="ЦОД: Менеджмент SVI (CRS326-R5B)"
} else={
  /interface vlan set [find where name="vlan-1001"] vlan-id=1001 interface=bridge comment="ЦОД: Менеджмент SVI (CRS326-R5B)"
}
:if ([:len [/ip address find where interface="ether1"]] = 0) do={
  /ip address add address=192.168.88.20/24 interface=ether1 comment="[СХЕМА] OOB Менеджмент (CRS326-R5B)"
} else={
  /ip address set [find where interface="ether1"] address=192.168.88.20/24 comment="[СХЕМА] OOB Менеджмент (CRS326-R5B)"
}
/ip dhcp-client
:if ([:len [find where interface="bridge"]] > 0) do={ remove [find where interface="bridge"] }
:if ([:len [find where interface="vlan-1001"]] > 0) do={
  set [find where interface="vlan-1001"] add-default-route=yes use-peer-dns=yes use-peer-ntp=yes disabled=no comment="[СХЕМА] DHCP-клиент управления CRS326-R5B (VLAN 1001)"
} else={
  :if ([:len [find where name="client1"]] > 0) do={
    set [find where name="client1"] interface=vlan-1001 add-default-route=yes use-peer-dns=yes use-peer-ntp=yes disabled=no comment="[СХЕМА] DHCP-клиент управления CRS326-R5B (VLAN 1001)"
  } else={
    add name=client1 interface=vlan-1001 add-default-route=yes use-peer-dns=yes use-peer-ntp=yes disabled=no comment="[СХЕМА] DHCP-клиент управления CRS326-R5B (VLAN 1001)"
  }
}
/interface list member
:if ([:len [find where interface="ether1" and list="OOB"]] = 0) do={ add interface=ether1 list=OOB comment="[СХЕМА] OOB Менеджмент" }
:if ([:len [find where interface="ether1" and list="LAN"]] = 0) do={ add interface=ether1 list=LAN comment="[СХЕМА] OOB доверенный" }
:if ([:len [find where interface="vlan-1001" and list="LAN"]] = 0) do={ add interface=vlan-1001 list=LAN comment="[СХЕМА] SVI управления ЦОД" }
:if ([:len [find where interface="ether1" and list="MGMT"]] = 0) do={ add interface=ether1 list=MGMT comment="[СХЕМА] OOB управление" }
:if ([:len [find where interface="vlan-1001" and list="MGMT"]] = 0) do={ add interface=vlan-1001 list=MGMT comment="[СХЕМА] SVI управления ЦОД" }

# 9. Firewall (Filter + RAW) для защиты плоскости управления коммутатором
/ip firewall filter
:if ([:len [find where comment~"Вход: разрешить управление через OOB"]] = 0) do={
  add action=accept chain=input connection-state=established,related,untracked comment="[СХЕМА] Вход: разрешить установленные и связанные соединения (established,related,untracked)"
  add action=drop chain=input connection-state=invalid comment="[СХЕМА] Вход: отбросить некорректные пакеты (invalid)"
  add action=drop chain=input src-address-list=PORT_SCANNERS comment="[СХЕМА] Вход: блокировать обнаруженных сканнеров портов"
  add action=drop chain=input src-address-list=BRUTEFORCE_BLACKLIST comment="[СХЕМА] Вход: блокировать источники подбора паролей"
  add action=accept chain=input in-interface-list=LAN protocol=icmp limit=50,100:packet comment="[СХЕМА] Вход: разрешить ICMP (ping) из LAN с ограничением частоты"
  add action=drop chain=input protocol=icmp comment="[СХЕМА] Вход: отбросить лишний ICMP (флуд / не из LAN)"
  add action=accept chain=input in-interface-list=MGMT comment="[СХЕМА] Вход: разрешить управление через OOB и VLAN 1001"
  add action=add-src-to-address-list address-list=PORT_SCANNERS address-list-timeout=15m chain=input connection-state=new in-interface-list=!OOB protocol=tcp psd=35,3s,3,1 comment="[СХЕМА] Вход: детектор сканирования портов (не OOB, PSD -> бан 15м)"
  add action=drop chain=input in-interface-list=!LAN comment="[СХЕМА] Вход: блокировать трафик не из LAN"
  add action=drop chain=input comment="[СХЕМА] Вход: блокировать остальной доступ к L2-коммутатору"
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

# 10. Логирование на Syslog (10.1.136.10 в VLAN 1051) и еженедельный автобэкап .rsc/.backup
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

:put "DONE_CRS326-R5B_CONFIGURED"
