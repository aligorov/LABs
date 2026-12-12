# CHR-NATIVE
/system identity set name=CRS520-R2
/ip dns set allow-remote-requests=yes servers=1.1.1.1,8.8.8.8
/system ntp server set enabled=yes use-local-clock=yes
/interface list add name=WAN
/interface list add name=LAN
/interface list add name=SYNC
/interface list add name=OOB
/interface list add name=MGMT

# OOB Management (ether1)
/ip address add address=192.168.88.252/24 interface=ether1 comment="OOB Management CRS520-R2"
/interface list member add list=OOB interface=ether1
/interface list member add list=MGMT interface=ether1
/interface list member add list=LAN interface=ether1
/interface list member add list=MGMT interface=lab-mgmt

# Core Bridge + RSTP (CRS520-4XS-16XQ port layout)
:local coreMac [/interface ethernet get [find where name="qsfp28-1-1"] orig-mac-address]
/interface bridge add name=bridge protocol-mode=rstp priority=0x2000 vlan-filtering=no igmp-snooping=yes admin-mac=$coreMac auto-mac=no
/interface bridge port add bridge=bridge interface=qsfp28-8-1 frame-types=admit-only-vlan-tagged comment="ISL CRS520-R2<->CRS520-R1"
/interface bridge port add bridge=bridge interface=sfp28-4 frame-types=admit-only-vlan-tagged comment="Transit CCR1036"
/interface bridge port add bridge=bridge interface=qsfp28-1-1 frame-types=admit-only-vlan-tagged comment="Zone 1 Baza (CRS510-Z1)"
/interface bridge port add bridge=bridge interface=qsfp28-2-1 frame-types=admit-only-vlan-tagged comment="Zone 2 Ofis (CRS510-Z2)"
/interface bridge port add bridge=bridge interface=qsfp28-3-1 frame-types=admit-only-vlan-tagged comment="Zone 3 Holodilnik (CRS510-Z3)"
/interface bridge port add bridge=bridge interface=qsfp28-4-1 frame-types=admit-only-vlan-tagged comment="Zone 4 Suhoi (CRS510-Z4)"
/interface bridge port add bridge=bridge interface=qsfp28-5-1 frame-types=admit-only-vlan-tagged comment="Zone 5 Genezis (Reserve)"
/interface bridge port add bridge=bridge interface=qsfp28-6-1 frame-types=admit-only-vlan-tagged comment="Zone 6 Snezhana (Reserve)"
/interface bridge port add bridge=bridge interface=qsfp28-7-1 frame-types=admit-only-vlan-tagged comment="Zone 7 Zebra (Reserve)"
/interface bridge port add bridge=bridge interface=qsfp28-12-1 frame-types=admit-only-vlan-tagged comment="Rack 5 CRS326-R5B (uplink on R2)"
/interface bridge port add bridge=bridge interface=qsfp28-13-1 frame-types=admit-only-vlan-tagged comment="Rack 6 CRS326-R6B"
/interface bridge port add bridge=bridge interface=qsfp28-14-1 frame-types=admit-only-vlan-tagged comment="Rack 7 CRS326-R7B"
/interface bridge port add bridge=bridge interface=qsfp28-15-1 frame-types=admit-only-vlan-tagged comment="Rack 8 CRS326-R8B"
/interface bridge port add bridge=bridge interface=qsfp28-16-1 frame-types=admit-only-vlan-tagged comment="Rack 9 CRS326-R9 (Dual-Homed)"

# Bridge VLAN table
/interface bridge vlan add bridge=bridge vlan-ids=1097 tagged=bridge,qsfp28-8-1 comment="SYNC R1<->R2"
/interface bridge vlan add bridge=bridge vlan-ids=1099 tagged=bridge,qsfp28-8-1,sfp28-4 comment="Transit CCR1036"
/interface bridge vlan add bridge=bridge vlan-ids=1001 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: Management"
/interface bridge vlan add bridge=bridge vlan-ids=1002 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: Prod Servers"
/interface bridge vlan add bridge=bridge vlan-ids=1003 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: IPMI/OOB"
/interface bridge vlan add bridge=bridge vlan-ids=1004 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: Hypervisors"
/interface bridge vlan add bridge=bridge vlan-ids=1005 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: Storage SAN"
/interface bridge vlan add bridge=bridge vlan-ids=1006 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: Backup"
/interface bridge vlan add bridge=bridge vlan-ids=1007 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: Storage Repl"
/interface bridge vlan add bridge=bridge vlan-ids=1009 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: Admin PC"
/interface bridge vlan add bridge=bridge vlan-ids=1020 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: Test Servers"
/interface bridge vlan add bridge=bridge vlan-ids=1021 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: Dev/CI-CD"
/interface bridge vlan add bridge=bridge vlan-ids=1030 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: Engineering"
/interface bridge vlan add bridge=bridge vlan-ids=1050 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: DMZ"
/interface bridge vlan add bridge=bridge vlan-ids=1051 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: Monitoring/Syslog"
/interface bridge vlan add bridge=bridge vlan-ids=1052 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1,qsfp28-12-1,qsfp28-13-1,qsfp28-14-1,qsfp28-15-1,qsfp28-16-1 comment="DC: VPN Pools"
/interface bridge vlan add bridge=bridge vlan-ids=911 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1 comment="WiFi: Staff"
/interface bridge vlan add bridge=bridge vlan-ids=912 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1 comment="WiFi: TSD"
/interface bridge vlan add bridge=bridge vlan-ids=919 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1 comment="WiFi: Guest Standard"
/interface bridge vlan add bridge=bridge vlan-ids=920 tagged=bridge,qsfp28-8-1,qsfp28-1-1,qsfp28-2-1,qsfp28-3-1,qsfp28-4-1 comment="WiFi: Guest VIP"
/interface bridge vlan add bridge=bridge vlan-ids=101 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Mgmt"
/interface bridge vlan add bridge=bridge vlan-ids=102 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Servers"
/interface bridge vlan add bridge=bridge vlan-ids=103 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: IPMI"
/interface bridge vlan add bridge=bridge vlan-ids=105 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: AdminPC"
/interface bridge vlan add bridge=bridge vlan-ids=110 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: StaffPC"
/interface bridge vlan add bridge=bridge vlan-ids=112 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: VoIP"
/interface bridge vlan add bridge=bridge vlan-ids=113 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Printers"
/interface bridge vlan add bridge=bridge vlan-ids=114 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: IPTV"
/interface bridge vlan add bridge=bridge vlan-ids=120 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: TestSrv"
/interface bridge vlan add bridge=bridge vlan-ids=121 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: TestPC"
/interface bridge vlan add bridge=bridge vlan-ids=130 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: CCTV"
/interface bridge vlan add bridge=bridge vlan-ids=131 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: SKUD"
/interface bridge vlan add bridge=bridge vlan-ids=132 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: SCADA"
/interface bridge vlan add bridge=bridge vlan-ids=181 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Tenant 1"
/interface bridge vlan add bridge=bridge vlan-ids=182 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Tenant 2"
/interface bridge vlan add bridge=bridge vlan-ids=183 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Tenant 3"
/interface bridge vlan add bridge=bridge vlan-ids=184 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Tenant 4"
/interface bridge vlan add bridge=bridge vlan-ids=185 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Tenant 5"
/interface bridge vlan add bridge=bridge vlan-ids=186 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Tenant 6"
/interface bridge vlan add bridge=bridge vlan-ids=187 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Tenant 7"
/interface bridge vlan add bridge=bridge vlan-ids=188 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Tenant 8"
/interface bridge vlan add bridge=bridge vlan-ids=189 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Tenant 9"
/interface bridge vlan add bridge=bridge vlan-ids=190 tagged=bridge,qsfp28-8-1,qsfp28-1-1 comment="Z1 Baza: Tenant 10"
/interface bridge vlan add bridge=bridge vlan-ids=201 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Mgmt"
/interface bridge vlan add bridge=bridge vlan-ids=202 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Servers"
/interface bridge vlan add bridge=bridge vlan-ids=203 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: IPMI"
/interface bridge vlan add bridge=bridge vlan-ids=205 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: AdminPC"
/interface bridge vlan add bridge=bridge vlan-ids=210 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: StaffPC"
/interface bridge vlan add bridge=bridge vlan-ids=212 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: VoIP"
/interface bridge vlan add bridge=bridge vlan-ids=213 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Printers"
/interface bridge vlan add bridge=bridge vlan-ids=214 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: IPTV"
/interface bridge vlan add bridge=bridge vlan-ids=220 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: TestSrv"
/interface bridge vlan add bridge=bridge vlan-ids=221 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: TestPC"
/interface bridge vlan add bridge=bridge vlan-ids=230 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: CCTV"
/interface bridge vlan add bridge=bridge vlan-ids=231 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: SKUD"
/interface bridge vlan add bridge=bridge vlan-ids=232 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: SCADA"
/interface bridge vlan add bridge=bridge vlan-ids=281 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Tenant 1"
/interface bridge vlan add bridge=bridge vlan-ids=282 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Tenant 2"
/interface bridge vlan add bridge=bridge vlan-ids=283 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Tenant 3"
/interface bridge vlan add bridge=bridge vlan-ids=284 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Tenant 4"
/interface bridge vlan add bridge=bridge vlan-ids=285 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Tenant 5"
/interface bridge vlan add bridge=bridge vlan-ids=286 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Tenant 6"
/interface bridge vlan add bridge=bridge vlan-ids=287 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Tenant 7"
/interface bridge vlan add bridge=bridge vlan-ids=288 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Tenant 8"
/interface bridge vlan add bridge=bridge vlan-ids=289 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Tenant 9"
/interface bridge vlan add bridge=bridge vlan-ids=290 tagged=bridge,qsfp28-8-1,qsfp28-2-1 comment="Z2 Ofis: Tenant 10"
/interface bridge vlan add bridge=bridge vlan-ids=301 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Mgmt"
/interface bridge vlan add bridge=bridge vlan-ids=302 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Servers"
/interface bridge vlan add bridge=bridge vlan-ids=303 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: IPMI"
/interface bridge vlan add bridge=bridge vlan-ids=305 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: AdminPC"
/interface bridge vlan add bridge=bridge vlan-ids=310 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: StaffPC"
/interface bridge vlan add bridge=bridge vlan-ids=312 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: VoIP"
/interface bridge vlan add bridge=bridge vlan-ids=313 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Printers"
/interface bridge vlan add bridge=bridge vlan-ids=314 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: IPTV"
/interface bridge vlan add bridge=bridge vlan-ids=320 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: TestSrv"
/interface bridge vlan add bridge=bridge vlan-ids=321 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: TestPC"
/interface bridge vlan add bridge=bridge vlan-ids=330 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: CCTV"
/interface bridge vlan add bridge=bridge vlan-ids=331 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: SKUD"
/interface bridge vlan add bridge=bridge vlan-ids=332 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: SCADA"
/interface bridge vlan add bridge=bridge vlan-ids=381 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Tenant 1"
/interface bridge vlan add bridge=bridge vlan-ids=382 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Tenant 2"
/interface bridge vlan add bridge=bridge vlan-ids=383 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Tenant 3"
/interface bridge vlan add bridge=bridge vlan-ids=384 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Tenant 4"
/interface bridge vlan add bridge=bridge vlan-ids=385 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Tenant 5"
/interface bridge vlan add bridge=bridge vlan-ids=386 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Tenant 6"
/interface bridge vlan add bridge=bridge vlan-ids=387 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Tenant 7"
/interface bridge vlan add bridge=bridge vlan-ids=388 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Tenant 8"
/interface bridge vlan add bridge=bridge vlan-ids=389 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Tenant 9"
/interface bridge vlan add bridge=bridge vlan-ids=390 tagged=bridge,qsfp28-8-1,qsfp28-3-1 comment="Z3 Holodilnik: Tenant 10"
/interface bridge vlan add bridge=bridge vlan-ids=401 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Mgmt"
/interface bridge vlan add bridge=bridge vlan-ids=402 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Servers"
/interface bridge vlan add bridge=bridge vlan-ids=403 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: IPMI"
/interface bridge vlan add bridge=bridge vlan-ids=405 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: AdminPC"
/interface bridge vlan add bridge=bridge vlan-ids=410 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: StaffPC"
/interface bridge vlan add bridge=bridge vlan-ids=412 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: VoIP"
/interface bridge vlan add bridge=bridge vlan-ids=413 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Printers"
/interface bridge vlan add bridge=bridge vlan-ids=414 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: IPTV"
/interface bridge vlan add bridge=bridge vlan-ids=420 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: TestSrv"
/interface bridge vlan add bridge=bridge vlan-ids=421 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: TestPC"
/interface bridge vlan add bridge=bridge vlan-ids=430 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: CCTV"
/interface bridge vlan add bridge=bridge vlan-ids=431 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: SKUD"
/interface bridge vlan add bridge=bridge vlan-ids=432 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: SCADA"
/interface bridge vlan add bridge=bridge vlan-ids=481 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Tenant 1"
/interface bridge vlan add bridge=bridge vlan-ids=482 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Tenant 2"
/interface bridge vlan add bridge=bridge vlan-ids=483 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Tenant 3"
/interface bridge vlan add bridge=bridge vlan-ids=484 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Tenant 4"
/interface bridge vlan add bridge=bridge vlan-ids=485 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Tenant 5"
/interface bridge vlan add bridge=bridge vlan-ids=486 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Tenant 6"
/interface bridge vlan add bridge=bridge vlan-ids=487 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Tenant 7"
/interface bridge vlan add bridge=bridge vlan-ids=488 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Tenant 8"
/interface bridge vlan add bridge=bridge vlan-ids=489 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Tenant 9"
/interface bridge vlan add bridge=bridge vlan-ids=490 tagged=bridge,qsfp28-8-1,qsfp28-4-1 comment="Z4 Suhoi: Tenant 10"
/interface bridge set bridge vlan-filtering=yes

# SYNC & Transit VLANs + VRRP Group Authority (Full Conntrack Sync)
/interface vlan add name=vlan-1097 vlan-id=1097 interface=bridge comment="SYNC R1<->R2"
/ip address add address=10.1.248.254/30 interface=vlan-1097 comment="SYNC Link"
/interface list member add list=SYNC interface=vlan-1097
/interface vlan add name=vlan-1099 vlan-id=1099 interface=bridge comment="Transit CCR1036"
/ip address add address=10.1.248.3/29 interface=vlan-1099 comment="Transit Real IP"
/interface vrrp add name=vrrp-1099 interface=vlan-1099 vrid=99 priority=100 preemption-mode=yes group-authority=self sync-connection-tracking=yes connection-tracking-mode=passive-active remote-address=10.1.248.253 comment="Primary VRRP Authority + Conntrack Sync"
/ip address add address=10.1.248.1/32 interface=vrrp-1099 comment="Transit VIP"
/interface list member add list=LAN interface=vlan-1099
/interface list member add list=LAN interface=vrrp-1099
/interface list member add list=LAN interface=lab-mgmt

# 4 WAN Providers on ether2 (via SW-ISP)
/interface vlan add name=vlan-isp1 vlan-id=2001 interface=sfp28-1 comment="ISP1 WAN"
/ip address add address=198.51.100.4/29 interface=vlan-isp1
/interface vrrp add name=vrrp-isp1 interface=vlan-isp1 vrid=201 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=198.51.100.2/32 interface=vrrp-isp1
/interface list member add list=WAN interface=vlan-isp1
/interface list member add list=WAN interface=vrrp-isp1
/interface vlan add name=vlan-isp2 vlan-id=2002 interface=sfp28-1 comment="ISP2 WAN"
/ip address add address=203.0.113.4/29 interface=vlan-isp2
/interface vrrp add name=vrrp-isp2 interface=vlan-isp2 vrid=202 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=203.0.113.2/32 interface=vrrp-isp2
/interface list member add list=WAN interface=vlan-isp2
/interface list member add list=WAN interface=vrrp-isp2
/interface vlan add name=vlan-isp3 vlan-id=2003 interface=sfp28-1 comment="ISP3 WAN"
/ip address add address=100.64.10.4/29 interface=vlan-isp3
/interface vrrp add name=vrrp-isp3 interface=vlan-isp3 vrid=203 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=100.64.10.2/32 interface=vrrp-isp3
/interface list member add list=WAN interface=vlan-isp3
/interface list member add list=WAN interface=vrrp-isp3
/interface vlan add name=vlan-isp4 vlan-id=2004 interface=sfp28-1 comment="ISP4 WAN"
/ip address add address=100.64.20.4/29 interface=vlan-isp4
/interface vrrp add name=vrrp-isp4 interface=vlan-isp4 vrid=204 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=100.64.20.2/32 interface=vrrp-isp4
/interface list member add list=WAN interface=vlan-isp4
/interface list member add list=WAN interface=vrrp-isp4

# Multi-WAN Failover Routes + NAT
/ip route add dst-address=0.0.0.0/0 gateway=198.51.100.1 distance=1 check-gateway=ping comment="ISP1 route"
/ip route add dst-address=0.0.0.0/0 gateway=203.0.113.1 distance=2 check-gateway=ping comment="ISP2 route"
/ip route add dst-address=0.0.0.0/0 gateway=100.64.10.1 distance=3 check-gateway=ping comment="ISP3 route"
/ip route add dst-address=0.0.0.0/0 gateway=100.64.20.1 distance=4 check-gateway=ping comment="ISP4 route"
/ip firewall nat add chain=srcnat out-interface-list=WAN action=masquerade comment="NAT all LAN/DC/Zones via active ISP"
/ip firewall filter add chain=input connection-state=established,related,untracked action=accept
/ip firewall filter add chain=input protocol=vrrp action=accept comment="Allow VRRP"
/ip firewall filter add chain=input in-interface-list=SYNC action=accept comment="Allow Conntrack Sync"
/ip firewall filter add chain=input in-interface-list=LAN action=accept comment="Allow LAN & lab-mgmt"
/ip firewall filter add chain=input action=drop comment="Drop external input"

# Zone, DC, and Wi-Fi SVIs + Synced VRRP + DHCP
/interface vlan add name=vlan-1001 vlan-id=1001 interface=bridge comment="DC: Management"
/ip address add address=10.1.0.3/24 interface=vlan-1001
/interface vrrp add name=vrrp-1001 interface=vlan-1001 vrid=1 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.0.1/32 interface=vrrp-1001
/interface list member add list=LAN interface=vlan-1001
/interface list member add list=LAN interface=vrrp-1001
/ip pool add name=pool-1001 ranges=10.1.0.50-10.1.0.249
/ip dhcp-server add name=dhcp-1001 interface=vrrp-1001 address-pool=pool-1001 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.0.0/24 gateway=10.1.0.1 dns-server=10.1.0.1 ntp-server=10.1.0.2,10.1.0.3
/interface vlan add name=vlan-1002 vlan-id=1002 interface=bridge comment="DC: Prod Servers"
/ip address add address=10.1.2.3/24 interface=vlan-1002
/interface vrrp add name=vrrp-1002 interface=vlan-1002 vrid=2 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.2.1/32 interface=vrrp-1002
/interface list member add list=LAN interface=vlan-1002
/interface list member add list=LAN interface=vrrp-1002
/ip pool add name=pool-1002 ranges=10.1.2.50-10.1.2.249
/ip dhcp-server add name=dhcp-1002 interface=vrrp-1002 address-pool=pool-1002 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.2.0/24 gateway=10.1.2.1 dns-server=10.1.2.1 ntp-server=10.1.2.2,10.1.2.3
/interface vlan add name=vlan-1003 vlan-id=1003 interface=bridge comment="DC: IPMI/OOB"
/ip address add address=10.1.3.3/24 interface=vlan-1003
/interface vrrp add name=vrrp-1003 interface=vlan-1003 vrid=3 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.3.1/32 interface=vrrp-1003
/interface list member add list=LAN interface=vlan-1003
/interface list member add list=LAN interface=vrrp-1003
/ip pool add name=pool-1003 ranges=10.1.3.50-10.1.3.249
/ip dhcp-server add name=dhcp-1003 interface=vrrp-1003 address-pool=pool-1003 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.3.0/24 gateway=10.1.3.1 dns-server=10.1.3.1 ntp-server=10.1.3.2,10.1.3.3
/interface vlan add name=vlan-1004 vlan-id=1004 interface=bridge comment="DC: Hypervisors"
/ip address add address=10.1.4.3/24 interface=vlan-1004
/interface vrrp add name=vrrp-1004 interface=vlan-1004 vrid=4 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.4.1/32 interface=vrrp-1004
/interface list member add list=LAN interface=vlan-1004
/interface list member add list=LAN interface=vrrp-1004
/ip pool add name=pool-1004 ranges=10.1.4.50-10.1.4.249
/ip dhcp-server add name=dhcp-1004 interface=vrrp-1004 address-pool=pool-1004 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.4.0/24 gateway=10.1.4.1 dns-server=10.1.4.1 ntp-server=10.1.4.2,10.1.4.3
/interface vlan add name=vlan-1005 vlan-id=1005 interface=bridge comment="DC: Storage SAN"
/ip address add address=10.1.5.3/24 interface=vlan-1005
/interface vrrp add name=vrrp-1005 interface=vlan-1005 vrid=5 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.5.1/32 interface=vrrp-1005
/interface list member add list=LAN interface=vlan-1005
/interface list member add list=LAN interface=vrrp-1005
/interface vlan add name=vlan-1006 vlan-id=1006 interface=bridge comment="DC: Backup"
/ip address add address=10.1.6.3/24 interface=vlan-1006
/interface vrrp add name=vrrp-1006 interface=vlan-1006 vrid=6 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.6.1/32 interface=vrrp-1006
/interface list member add list=LAN interface=vlan-1006
/interface list member add list=LAN interface=vrrp-1006
/ip pool add name=pool-1006 ranges=10.1.6.50-10.1.6.249
/ip dhcp-server add name=dhcp-1006 interface=vrrp-1006 address-pool=pool-1006 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.6.0/24 gateway=10.1.6.1 dns-server=10.1.6.1 ntp-server=10.1.6.2,10.1.6.3
/interface vlan add name=vlan-1007 vlan-id=1007 interface=bridge comment="DC: Storage Repl"
/ip address add address=10.1.7.3/24 interface=vlan-1007
/interface vrrp add name=vrrp-1007 interface=vlan-1007 vrid=7 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.7.1/32 interface=vrrp-1007
/interface list member add list=LAN interface=vlan-1007
/interface list member add list=LAN interface=vrrp-1007
/interface vlan add name=vlan-1009 vlan-id=1009 interface=bridge comment="DC: Admin PC"
/ip address add address=10.1.9.3/24 interface=vlan-1009
/interface vrrp add name=vrrp-1009 interface=vlan-1009 vrid=8 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.9.1/32 interface=vrrp-1009
/interface list member add list=LAN interface=vlan-1009
/interface list member add list=LAN interface=vrrp-1009
/ip pool add name=pool-1009 ranges=10.1.9.50-10.1.9.249
/ip dhcp-server add name=dhcp-1009 interface=vrrp-1009 address-pool=pool-1009 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.9.0/24 gateway=10.1.9.1 dns-server=10.1.9.1 ntp-server=10.1.9.2,10.1.9.3
/interface vlan add name=vlan-1020 vlan-id=1020 interface=bridge comment="DC: Test Servers"
/ip address add address=10.1.20.3/24 interface=vlan-1020
/interface vrrp add name=vrrp-1020 interface=vlan-1020 vrid=9 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.20.1/32 interface=vrrp-1020
/interface list member add list=LAN interface=vlan-1020
/interface list member add list=LAN interface=vrrp-1020
/ip pool add name=pool-1020 ranges=10.1.20.50-10.1.20.249
/ip dhcp-server add name=dhcp-1020 interface=vrrp-1020 address-pool=pool-1020 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.20.0/24 gateway=10.1.20.1 dns-server=10.1.20.1 ntp-server=10.1.20.2,10.1.20.3
/interface vlan add name=vlan-1021 vlan-id=1021 interface=bridge comment="DC: Dev/CI-CD"
/ip address add address=10.1.21.3/24 interface=vlan-1021
/interface vrrp add name=vrrp-1021 interface=vlan-1021 vrid=10 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.21.1/32 interface=vrrp-1021
/interface list member add list=LAN interface=vlan-1021
/interface list member add list=LAN interface=vrrp-1021
/ip pool add name=pool-1021 ranges=10.1.21.50-10.1.21.249
/ip dhcp-server add name=dhcp-1021 interface=vrrp-1021 address-pool=pool-1021 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.21.0/24 gateway=10.1.21.1 dns-server=10.1.21.1 ntp-server=10.1.21.2,10.1.21.3
/interface vlan add name=vlan-1030 vlan-id=1030 interface=bridge comment="DC: Engineering"
/ip address add address=10.1.30.3/24 interface=vlan-1030
/interface vrrp add name=vrrp-1030 interface=vlan-1030 vrid=11 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.30.1/32 interface=vrrp-1030
/interface list member add list=LAN interface=vlan-1030
/interface list member add list=LAN interface=vrrp-1030
/ip pool add name=pool-1030 ranges=10.1.30.50-10.1.30.249
/ip dhcp-server add name=dhcp-1030 interface=vrrp-1030 address-pool=pool-1030 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.30.0/24 gateway=10.1.30.1 dns-server=10.1.30.1 ntp-server=10.1.30.2,10.1.30.3
/interface vlan add name=vlan-1050 vlan-id=1050 interface=bridge comment="DC: DMZ"
/ip address add address=10.1.50.3/24 interface=vlan-1050
/interface vrrp add name=vrrp-1050 interface=vlan-1050 vrid=12 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.50.1/32 interface=vrrp-1050
/interface list member add list=LAN interface=vlan-1050
/interface list member add list=LAN interface=vrrp-1050
/ip pool add name=pool-1050 ranges=10.1.50.50-10.1.50.249
/ip dhcp-server add name=dhcp-1050 interface=vrrp-1050 address-pool=pool-1050 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.50.0/24 gateway=10.1.50.1 dns-server=10.1.50.1 ntp-server=10.1.50.2,10.1.50.3
/interface vlan add name=vlan-1051 vlan-id=1051 interface=bridge comment="DC: Monitoring/Syslog"
/ip address add address=10.1.136.3/24 interface=vlan-1051
/interface vrrp add name=vrrp-1051 interface=vlan-1051 vrid=13 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.136.1/32 interface=vrrp-1051
/interface list member add list=LAN interface=vlan-1051
/interface list member add list=LAN interface=vrrp-1051
/ip pool add name=pool-1051 ranges=10.1.136.50-10.1.136.249
/ip dhcp-server add name=dhcp-1051 interface=vrrp-1051 address-pool=pool-1051 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.136.0/24 gateway=10.1.136.1 dns-server=10.1.136.1 ntp-server=10.1.136.2,10.1.136.3
/interface vlan add name=vlan-1052 vlan-id=1052 interface=bridge comment="DC: VPN Pools"
/ip address add address=10.1.144.3/24 interface=vlan-1052
/interface vrrp add name=vrrp-1052 interface=vlan-1052 vrid=14 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.1.144.1/32 interface=vrrp-1052
/interface list member add list=LAN interface=vlan-1052
/interface list member add list=LAN interface=vrrp-1052
/ip pool add name=pool-1052 ranges=10.1.144.50-10.1.144.249
/ip dhcp-server add name=dhcp-1052 interface=vrrp-1052 address-pool=pool-1052 lease-time=12h disabled=no
/ip dhcp-server network add address=10.1.144.0/24 gateway=10.1.144.1 dns-server=10.1.144.1 ntp-server=10.1.144.2,10.1.144.3
/interface vlan add name=vlan-911 vlan-id=911 interface=bridge comment="WiFi: Staff"
/ip address add address=10.9.11.3/24 interface=vlan-911
/interface vrrp add name=vrrp-911 interface=vlan-911 vrid=161 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.9.11.1/32 interface=vrrp-911
/interface list member add list=LAN interface=vlan-911
/interface list member add list=LAN interface=vrrp-911
/ip pool add name=pool-911 ranges=10.9.11.50-10.9.11.249
/ip dhcp-server add name=dhcp-911 interface=vrrp-911 address-pool=pool-911 lease-time=12h disabled=no
/ip dhcp-server network add address=10.9.11.0/24 gateway=10.9.11.1 dns-server=10.9.11.1 ntp-server=10.9.11.2,10.9.11.3
/interface vlan add name=vlan-912 vlan-id=912 interface=bridge comment="WiFi: TSD"
/ip address add address=10.9.12.3/24 interface=vlan-912
/interface vrrp add name=vrrp-912 interface=vlan-912 vrid=162 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.9.12.1/32 interface=vrrp-912
/interface list member add list=LAN interface=vlan-912
/interface list member add list=LAN interface=vrrp-912
/ip pool add name=pool-912 ranges=10.9.12.50-10.9.12.249
/ip dhcp-server add name=dhcp-912 interface=vrrp-912 address-pool=pool-912 lease-time=12h disabled=no
/ip dhcp-server network add address=10.9.12.0/24 gateway=10.9.12.1 dns-server=10.9.12.1 ntp-server=10.9.12.2,10.9.12.3
/interface vlan add name=vlan-919 vlan-id=919 interface=bridge comment="WiFi: Guest Standard"
/ip address add address=10.9.64.3/23 interface=vlan-919
/interface vrrp add name=vrrp-919 interface=vlan-919 vrid=163 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.9.64.1/32 interface=vrrp-919
/interface list member add list=LAN interface=vlan-919
/interface list member add list=LAN interface=vrrp-919
/ip pool add name=pool-919 ranges=10.9.64.50-10.9.65.249
/ip dhcp-server add name=dhcp-919 interface=vrrp-919 address-pool=pool-919 lease-time=12h disabled=no
/ip dhcp-server network add address=10.9.64.0/23 gateway=10.9.64.1 dns-server=10.9.64.1 ntp-server=10.9.64.2,10.9.64.3
/interface vlan add name=vlan-920 vlan-id=920 interface=bridge comment="WiFi: Guest VIP"
/ip address add address=10.9.20.3/24 interface=vlan-920
/interface vrrp add name=vrrp-920 interface=vlan-920 vrid=164 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.9.20.1/32 interface=vrrp-920
/interface list member add list=LAN interface=vlan-920
/interface list member add list=LAN interface=vrrp-920
/ip pool add name=pool-920 ranges=10.9.20.50-10.9.20.249
/ip dhcp-server add name=dhcp-920 interface=vrrp-920 address-pool=pool-920 lease-time=12h disabled=no
/ip dhcp-server network add address=10.9.20.0/24 gateway=10.9.20.1 dns-server=10.9.20.1 ntp-server=10.9.20.2,10.9.20.3
/interface vlan add name=vlan-101 vlan-id=101 interface=bridge comment="Z1 Baza: Mgmt"
/ip address add address=10.2.0.3/24 interface=vlan-101
/interface vrrp add name=vrrp-101 interface=vlan-101 vrid=21 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.0.1/32 interface=vrrp-101
/interface list member add list=LAN interface=vlan-101
/interface list member add list=LAN interface=vrrp-101
/ip pool add name=pool-101 ranges=10.2.0.50-10.2.0.249
/ip dhcp-server add name=dhcp-101 interface=vrrp-101 address-pool=pool-101 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.0.0/24 gateway=10.2.0.1 dns-server=10.2.0.1 ntp-server=10.2.0.2,10.2.0.3
/interface vlan add name=vlan-102 vlan-id=102 interface=bridge comment="Z1 Baza: Servers"
/ip address add address=10.2.2.3/24 interface=vlan-102
/interface vrrp add name=vrrp-102 interface=vlan-102 vrid=22 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.2.1/32 interface=vrrp-102
/interface list member add list=LAN interface=vlan-102
/interface list member add list=LAN interface=vrrp-102
/ip pool add name=pool-102 ranges=10.2.2.50-10.2.2.249
/ip dhcp-server add name=dhcp-102 interface=vrrp-102 address-pool=pool-102 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.2.0/24 gateway=10.2.2.1 dns-server=10.2.2.1 ntp-server=10.2.2.2,10.2.2.3
/interface vlan add name=vlan-103 vlan-id=103 interface=bridge comment="Z1 Baza: IPMI"
/ip address add address=10.2.3.3/24 interface=vlan-103
/interface vrrp add name=vrrp-103 interface=vlan-103 vrid=23 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.3.1/32 interface=vrrp-103
/interface list member add list=LAN interface=vlan-103
/interface list member add list=LAN interface=vrrp-103
/interface vlan add name=vlan-105 vlan-id=105 interface=bridge comment="Z1 Baza: AdminPC"
/ip address add address=10.2.5.3/24 interface=vlan-105
/interface vrrp add name=vrrp-105 interface=vlan-105 vrid=24 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.5.1/32 interface=vrrp-105
/interface list member add list=LAN interface=vlan-105
/interface list member add list=LAN interface=vrrp-105
/ip pool add name=pool-105 ranges=10.2.5.50-10.2.5.249
/ip dhcp-server add name=dhcp-105 interface=vrrp-105 address-pool=pool-105 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.5.0/24 gateway=10.2.5.1 dns-server=10.2.5.1 ntp-server=10.2.5.2,10.2.5.3
/interface vlan add name=vlan-110 vlan-id=110 interface=bridge comment="Z1 Baza: StaffPC"
/ip address add address=10.2.10.3/24 interface=vlan-110
/interface vrrp add name=vrrp-110 interface=vlan-110 vrid=25 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.10.1/32 interface=vrrp-110
/interface list member add list=LAN interface=vlan-110
/interface list member add list=LAN interface=vrrp-110
/ip pool add name=pool-110 ranges=10.2.10.50-10.2.10.249
/ip dhcp-server add name=dhcp-110 interface=vrrp-110 address-pool=pool-110 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.10.0/24 gateway=10.2.10.1 dns-server=10.2.10.1 ntp-server=10.2.10.2,10.2.10.3
/interface vlan add name=vlan-112 vlan-id=112 interface=bridge comment="Z1 Baza: VoIP"
/ip address add address=10.2.12.3/24 interface=vlan-112
/interface vrrp add name=vrrp-112 interface=vlan-112 vrid=26 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.12.1/32 interface=vrrp-112
/interface list member add list=LAN interface=vlan-112
/interface list member add list=LAN interface=vrrp-112
/ip pool add name=pool-112 ranges=10.2.12.50-10.2.12.249
/ip dhcp-server add name=dhcp-112 interface=vrrp-112 address-pool=pool-112 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.12.0/24 gateway=10.2.12.1 dns-server=10.2.12.1 ntp-server=10.2.12.2,10.2.12.3
/interface vlan add name=vlan-113 vlan-id=113 interface=bridge comment="Z1 Baza: Printers"
/ip address add address=10.2.13.3/24 interface=vlan-113
/interface vrrp add name=vrrp-113 interface=vlan-113 vrid=27 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.13.1/32 interface=vrrp-113
/interface list member add list=LAN interface=vlan-113
/interface list member add list=LAN interface=vrrp-113
/ip pool add name=pool-113 ranges=10.2.13.50-10.2.13.249
/ip dhcp-server add name=dhcp-113 interface=vrrp-113 address-pool=pool-113 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.13.0/24 gateway=10.2.13.1 dns-server=10.2.13.1 ntp-server=10.2.13.2,10.2.13.3
/interface vlan add name=vlan-114 vlan-id=114 interface=bridge comment="Z1 Baza: IPTV"
/ip address add address=10.2.14.3/24 interface=vlan-114
/interface vrrp add name=vrrp-114 interface=vlan-114 vrid=28 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.14.1/32 interface=vrrp-114
/interface list member add list=LAN interface=vlan-114
/interface list member add list=LAN interface=vrrp-114
/ip pool add name=pool-114 ranges=10.2.14.50-10.2.14.249
/ip dhcp-server add name=dhcp-114 interface=vrrp-114 address-pool=pool-114 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.14.0/24 gateway=10.2.14.1 dns-server=10.2.14.1 ntp-server=10.2.14.2,10.2.14.3
/interface vlan add name=vlan-120 vlan-id=120 interface=bridge comment="Z1 Baza: TestSrv"
/ip address add address=10.2.20.3/24 interface=vlan-120
/interface vrrp add name=vrrp-120 interface=vlan-120 vrid=29 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.20.1/32 interface=vrrp-120
/interface list member add list=LAN interface=vlan-120
/interface list member add list=LAN interface=vrrp-120
/ip pool add name=pool-120 ranges=10.2.20.50-10.2.20.249
/ip dhcp-server add name=dhcp-120 interface=vrrp-120 address-pool=pool-120 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.20.0/24 gateway=10.2.20.1 dns-server=10.2.20.1 ntp-server=10.2.20.2,10.2.20.3
/interface vlan add name=vlan-121 vlan-id=121 interface=bridge comment="Z1 Baza: TestPC"
/ip address add address=10.2.21.3/24 interface=vlan-121
/interface vrrp add name=vrrp-121 interface=vlan-121 vrid=30 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.21.1/32 interface=vrrp-121
/interface list member add list=LAN interface=vlan-121
/interface list member add list=LAN interface=vrrp-121
/ip pool add name=pool-121 ranges=10.2.21.50-10.2.21.249
/ip dhcp-server add name=dhcp-121 interface=vrrp-121 address-pool=pool-121 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.21.0/24 gateway=10.2.21.1 dns-server=10.2.21.1 ntp-server=10.2.21.2,10.2.21.3
/interface vlan add name=vlan-130 vlan-id=130 interface=bridge comment="Z1 Baza: CCTV"
/ip address add address=10.2.30.3/24 interface=vlan-130
/interface vrrp add name=vrrp-130 interface=vlan-130 vrid=31 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.30.1/32 interface=vrrp-130
/interface list member add list=LAN interface=vlan-130
/interface list member add list=LAN interface=vrrp-130
/ip pool add name=pool-130 ranges=10.2.30.50-10.2.30.249
/ip dhcp-server add name=dhcp-130 interface=vrrp-130 address-pool=pool-130 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.30.0/24 gateway=10.2.30.1 dns-server=10.2.30.1 ntp-server=10.2.30.2,10.2.30.3
/interface vlan add name=vlan-131 vlan-id=131 interface=bridge comment="Z1 Baza: SKUD"
/ip address add address=10.2.31.3/24 interface=vlan-131
/interface vrrp add name=vrrp-131 interface=vlan-131 vrid=32 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.31.1/32 interface=vrrp-131
/interface list member add list=LAN interface=vlan-131
/interface list member add list=LAN interface=vrrp-131
/ip pool add name=pool-131 ranges=10.2.31.50-10.2.31.249
/ip dhcp-server add name=dhcp-131 interface=vrrp-131 address-pool=pool-131 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.31.0/24 gateway=10.2.31.1 dns-server=10.2.31.1 ntp-server=10.2.31.2,10.2.31.3
/interface vlan add name=vlan-132 vlan-id=132 interface=bridge comment="Z1 Baza: SCADA"
/ip address add address=10.2.32.3/24 interface=vlan-132
/interface vrrp add name=vrrp-132 interface=vlan-132 vrid=33 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.32.1/32 interface=vrrp-132
/interface list member add list=LAN interface=vlan-132
/interface list member add list=LAN interface=vrrp-132
/ip pool add name=pool-132 ranges=10.2.32.50-10.2.32.249
/ip dhcp-server add name=dhcp-132 interface=vrrp-132 address-pool=pool-132 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.32.0/24 gateway=10.2.32.1 dns-server=10.2.32.1 ntp-server=10.2.32.2,10.2.32.3
/interface vlan add name=vlan-181 vlan-id=181 interface=bridge comment="Z1 Baza: Tenant 1"
/ip address add address=10.2.160.3/24 interface=vlan-181
/interface vrrp add name=vrrp-181 interface=vlan-181 vrid=34 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.160.1/32 interface=vrrp-181
/interface list member add list=LAN interface=vlan-181
/interface list member add list=LAN interface=vrrp-181
/ip pool add name=pool-181 ranges=10.2.160.50-10.2.160.249
/ip dhcp-server add name=dhcp-181 interface=vrrp-181 address-pool=pool-181 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.160.0/24 gateway=10.2.160.1 dns-server=10.2.160.1 ntp-server=10.2.160.2,10.2.160.3
/interface vlan add name=vlan-182 vlan-id=182 interface=bridge comment="Z1 Baza: Tenant 2"
/ip address add address=10.2.168.3/24 interface=vlan-182
/interface vrrp add name=vrrp-182 interface=vlan-182 vrid=35 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.168.1/32 interface=vrrp-182
/interface list member add list=LAN interface=vlan-182
/interface list member add list=LAN interface=vrrp-182
/ip pool add name=pool-182 ranges=10.2.168.50-10.2.168.249
/ip dhcp-server add name=dhcp-182 interface=vrrp-182 address-pool=pool-182 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.168.0/24 gateway=10.2.168.1 dns-server=10.2.168.1 ntp-server=10.2.168.2,10.2.168.3
/interface vlan add name=vlan-183 vlan-id=183 interface=bridge comment="Z1 Baza: Tenant 3"
/ip address add address=10.2.176.3/24 interface=vlan-183
/interface vrrp add name=vrrp-183 interface=vlan-183 vrid=36 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.176.1/32 interface=vrrp-183
/interface list member add list=LAN interface=vlan-183
/interface list member add list=LAN interface=vrrp-183
/ip pool add name=pool-183 ranges=10.2.176.50-10.2.176.249
/ip dhcp-server add name=dhcp-183 interface=vrrp-183 address-pool=pool-183 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.176.0/24 gateway=10.2.176.1 dns-server=10.2.176.1 ntp-server=10.2.176.2,10.2.176.3
/interface vlan add name=vlan-184 vlan-id=184 interface=bridge comment="Z1 Baza: Tenant 4"
/ip address add address=10.2.184.3/24 interface=vlan-184
/interface vrrp add name=vrrp-184 interface=vlan-184 vrid=37 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.184.1/32 interface=vrrp-184
/interface list member add list=LAN interface=vlan-184
/interface list member add list=LAN interface=vrrp-184
/ip pool add name=pool-184 ranges=10.2.184.50-10.2.184.249
/ip dhcp-server add name=dhcp-184 interface=vrrp-184 address-pool=pool-184 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.184.0/24 gateway=10.2.184.1 dns-server=10.2.184.1 ntp-server=10.2.184.2,10.2.184.3
/interface vlan add name=vlan-185 vlan-id=185 interface=bridge comment="Z1 Baza: Tenant 5"
/ip address add address=10.2.192.3/24 interface=vlan-185
/interface vrrp add name=vrrp-185 interface=vlan-185 vrid=38 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.192.1/32 interface=vrrp-185
/interface list member add list=LAN interface=vlan-185
/interface list member add list=LAN interface=vrrp-185
/ip pool add name=pool-185 ranges=10.2.192.50-10.2.192.249
/ip dhcp-server add name=dhcp-185 interface=vrrp-185 address-pool=pool-185 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.192.0/24 gateway=10.2.192.1 dns-server=10.2.192.1 ntp-server=10.2.192.2,10.2.192.3
/interface vlan add name=vlan-186 vlan-id=186 interface=bridge comment="Z1 Baza: Tenant 6"
/ip address add address=10.2.200.3/24 interface=vlan-186
/interface vrrp add name=vrrp-186 interface=vlan-186 vrid=39 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.200.1/32 interface=vrrp-186
/interface list member add list=LAN interface=vlan-186
/interface list member add list=LAN interface=vrrp-186
/ip pool add name=pool-186 ranges=10.2.200.50-10.2.200.249
/ip dhcp-server add name=dhcp-186 interface=vrrp-186 address-pool=pool-186 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.200.0/24 gateway=10.2.200.1 dns-server=10.2.200.1 ntp-server=10.2.200.2,10.2.200.3
/interface vlan add name=vlan-187 vlan-id=187 interface=bridge comment="Z1 Baza: Tenant 7"
/ip address add address=10.2.208.3/24 interface=vlan-187
/interface vrrp add name=vrrp-187 interface=vlan-187 vrid=40 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.208.1/32 interface=vrrp-187
/interface list member add list=LAN interface=vlan-187
/interface list member add list=LAN interface=vrrp-187
/ip pool add name=pool-187 ranges=10.2.208.50-10.2.208.249
/ip dhcp-server add name=dhcp-187 interface=vrrp-187 address-pool=pool-187 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.208.0/24 gateway=10.2.208.1 dns-server=10.2.208.1 ntp-server=10.2.208.2,10.2.208.3
/interface vlan add name=vlan-188 vlan-id=188 interface=bridge comment="Z1 Baza: Tenant 8"
/ip address add address=10.2.216.3/24 interface=vlan-188
/interface vrrp add name=vrrp-188 interface=vlan-188 vrid=41 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.216.1/32 interface=vrrp-188
/interface list member add list=LAN interface=vlan-188
/interface list member add list=LAN interface=vrrp-188
/ip pool add name=pool-188 ranges=10.2.216.50-10.2.216.249
/ip dhcp-server add name=dhcp-188 interface=vrrp-188 address-pool=pool-188 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.216.0/24 gateway=10.2.216.1 dns-server=10.2.216.1 ntp-server=10.2.216.2,10.2.216.3
/interface vlan add name=vlan-189 vlan-id=189 interface=bridge comment="Z1 Baza: Tenant 9"
/ip address add address=10.2.224.3/24 interface=vlan-189
/interface vrrp add name=vrrp-189 interface=vlan-189 vrid=42 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.224.1/32 interface=vrrp-189
/interface list member add list=LAN interface=vlan-189
/interface list member add list=LAN interface=vrrp-189
/ip pool add name=pool-189 ranges=10.2.224.50-10.2.224.249
/ip dhcp-server add name=dhcp-189 interface=vrrp-189 address-pool=pool-189 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.224.0/24 gateway=10.2.224.1 dns-server=10.2.224.1 ntp-server=10.2.224.2,10.2.224.3
/interface vlan add name=vlan-190 vlan-id=190 interface=bridge comment="Z1 Baza: Tenant 10"
/ip address add address=10.2.232.3/24 interface=vlan-190
/interface vrrp add name=vrrp-190 interface=vlan-190 vrid=43 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.2.232.1/32 interface=vrrp-190
/interface list member add list=LAN interface=vlan-190
/interface list member add list=LAN interface=vrrp-190
/ip pool add name=pool-190 ranges=10.2.232.50-10.2.232.249
/ip dhcp-server add name=dhcp-190 interface=vrrp-190 address-pool=pool-190 lease-time=12h disabled=no
/ip dhcp-server network add address=10.2.232.0/24 gateway=10.2.232.1 dns-server=10.2.232.1 ntp-server=10.2.232.2,10.2.232.3
/interface vlan add name=vlan-201 vlan-id=201 interface=bridge comment="Z2 Ofis: Mgmt"
/ip address add address=10.3.0.3/24 interface=vlan-201
/interface vrrp add name=vrrp-201 interface=vlan-201 vrid=51 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.0.1/32 interface=vrrp-201
/interface list member add list=LAN interface=vlan-201
/interface list member add list=LAN interface=vrrp-201
/ip pool add name=pool-201 ranges=10.3.0.50-10.3.0.249
/ip dhcp-server add name=dhcp-201 interface=vrrp-201 address-pool=pool-201 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.0.0/24 gateway=10.3.0.1 dns-server=10.3.0.1 ntp-server=10.3.0.2,10.3.0.3
/interface vlan add name=vlan-202 vlan-id=202 interface=bridge comment="Z2 Ofis: Servers"
/ip address add address=10.3.2.3/24 interface=vlan-202
/interface vrrp add name=vrrp-202 interface=vlan-202 vrid=52 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.2.1/32 interface=vrrp-202
/interface list member add list=LAN interface=vlan-202
/interface list member add list=LAN interface=vrrp-202
/ip pool add name=pool-202 ranges=10.3.2.50-10.3.2.249
/ip dhcp-server add name=dhcp-202 interface=vrrp-202 address-pool=pool-202 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.2.0/24 gateway=10.3.2.1 dns-server=10.3.2.1 ntp-server=10.3.2.2,10.3.2.3
/interface vlan add name=vlan-203 vlan-id=203 interface=bridge comment="Z2 Ofis: IPMI"
/ip address add address=10.3.3.3/24 interface=vlan-203
/interface vrrp add name=vrrp-203 interface=vlan-203 vrid=53 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.3.1/32 interface=vrrp-203
/interface list member add list=LAN interface=vlan-203
/interface list member add list=LAN interface=vrrp-203
/interface vlan add name=vlan-205 vlan-id=205 interface=bridge comment="Z2 Ofis: AdminPC"
/ip address add address=10.3.5.3/24 interface=vlan-205
/interface vrrp add name=vrrp-205 interface=vlan-205 vrid=54 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.5.1/32 interface=vrrp-205
/interface list member add list=LAN interface=vlan-205
/interface list member add list=LAN interface=vrrp-205
/ip pool add name=pool-205 ranges=10.3.5.50-10.3.5.249
/ip dhcp-server add name=dhcp-205 interface=vrrp-205 address-pool=pool-205 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.5.0/24 gateway=10.3.5.1 dns-server=10.3.5.1 ntp-server=10.3.5.2,10.3.5.3
/interface vlan add name=vlan-210 vlan-id=210 interface=bridge comment="Z2 Ofis: StaffPC"
/ip address add address=10.3.10.3/24 interface=vlan-210
/interface vrrp add name=vrrp-210 interface=vlan-210 vrid=55 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.10.1/32 interface=vrrp-210
/interface list member add list=LAN interface=vlan-210
/interface list member add list=LAN interface=vrrp-210
/ip pool add name=pool-210 ranges=10.3.10.50-10.3.10.249
/ip dhcp-server add name=dhcp-210 interface=vrrp-210 address-pool=pool-210 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.10.0/24 gateway=10.3.10.1 dns-server=10.3.10.1 ntp-server=10.3.10.2,10.3.10.3
/interface vlan add name=vlan-212 vlan-id=212 interface=bridge comment="Z2 Ofis: VoIP"
/ip address add address=10.3.12.3/24 interface=vlan-212
/interface vrrp add name=vrrp-212 interface=vlan-212 vrid=56 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.12.1/32 interface=vrrp-212
/interface list member add list=LAN interface=vlan-212
/interface list member add list=LAN interface=vrrp-212
/ip pool add name=pool-212 ranges=10.3.12.50-10.3.12.249
/ip dhcp-server add name=dhcp-212 interface=vrrp-212 address-pool=pool-212 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.12.0/24 gateway=10.3.12.1 dns-server=10.3.12.1 ntp-server=10.3.12.2,10.3.12.3
/interface vlan add name=vlan-213 vlan-id=213 interface=bridge comment="Z2 Ofis: Printers"
/ip address add address=10.3.13.3/24 interface=vlan-213
/interface vrrp add name=vrrp-213 interface=vlan-213 vrid=57 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.13.1/32 interface=vrrp-213
/interface list member add list=LAN interface=vlan-213
/interface list member add list=LAN interface=vrrp-213
/ip pool add name=pool-213 ranges=10.3.13.50-10.3.13.249
/ip dhcp-server add name=dhcp-213 interface=vrrp-213 address-pool=pool-213 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.13.0/24 gateway=10.3.13.1 dns-server=10.3.13.1 ntp-server=10.3.13.2,10.3.13.3
/interface vlan add name=vlan-214 vlan-id=214 interface=bridge comment="Z2 Ofis: IPTV"
/ip address add address=10.3.14.3/24 interface=vlan-214
/interface vrrp add name=vrrp-214 interface=vlan-214 vrid=58 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.14.1/32 interface=vrrp-214
/interface list member add list=LAN interface=vlan-214
/interface list member add list=LAN interface=vrrp-214
/ip pool add name=pool-214 ranges=10.3.14.50-10.3.14.249
/ip dhcp-server add name=dhcp-214 interface=vrrp-214 address-pool=pool-214 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.14.0/24 gateway=10.3.14.1 dns-server=10.3.14.1 ntp-server=10.3.14.2,10.3.14.3
/interface vlan add name=vlan-220 vlan-id=220 interface=bridge comment="Z2 Ofis: TestSrv"
/ip address add address=10.3.20.3/24 interface=vlan-220
/interface vrrp add name=vrrp-220 interface=vlan-220 vrid=59 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.20.1/32 interface=vrrp-220
/interface list member add list=LAN interface=vlan-220
/interface list member add list=LAN interface=vrrp-220
/ip pool add name=pool-220 ranges=10.3.20.50-10.3.20.249
/ip dhcp-server add name=dhcp-220 interface=vrrp-220 address-pool=pool-220 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.20.0/24 gateway=10.3.20.1 dns-server=10.3.20.1 ntp-server=10.3.20.2,10.3.20.3
/interface vlan add name=vlan-221 vlan-id=221 interface=bridge comment="Z2 Ofis: TestPC"
/ip address add address=10.3.21.3/24 interface=vlan-221
/interface vrrp add name=vrrp-221 interface=vlan-221 vrid=60 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.21.1/32 interface=vrrp-221
/interface list member add list=LAN interface=vlan-221
/interface list member add list=LAN interface=vrrp-221
/ip pool add name=pool-221 ranges=10.3.21.50-10.3.21.249
/ip dhcp-server add name=dhcp-221 interface=vrrp-221 address-pool=pool-221 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.21.0/24 gateway=10.3.21.1 dns-server=10.3.21.1 ntp-server=10.3.21.2,10.3.21.3
/interface vlan add name=vlan-230 vlan-id=230 interface=bridge comment="Z2 Ofis: CCTV"
/ip address add address=10.3.30.3/24 interface=vlan-230
/interface vrrp add name=vrrp-230 interface=vlan-230 vrid=61 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.30.1/32 interface=vrrp-230
/interface list member add list=LAN interface=vlan-230
/interface list member add list=LAN interface=vrrp-230
/ip pool add name=pool-230 ranges=10.3.30.50-10.3.30.249
/ip dhcp-server add name=dhcp-230 interface=vrrp-230 address-pool=pool-230 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.30.0/24 gateway=10.3.30.1 dns-server=10.3.30.1 ntp-server=10.3.30.2,10.3.30.3
/interface vlan add name=vlan-231 vlan-id=231 interface=bridge comment="Z2 Ofis: SKUD"
/ip address add address=10.3.31.3/24 interface=vlan-231
/interface vrrp add name=vrrp-231 interface=vlan-231 vrid=62 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.31.1/32 interface=vrrp-231
/interface list member add list=LAN interface=vlan-231
/interface list member add list=LAN interface=vrrp-231
/ip pool add name=pool-231 ranges=10.3.31.50-10.3.31.249
/ip dhcp-server add name=dhcp-231 interface=vrrp-231 address-pool=pool-231 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.31.0/24 gateway=10.3.31.1 dns-server=10.3.31.1 ntp-server=10.3.31.2,10.3.31.3
/interface vlan add name=vlan-232 vlan-id=232 interface=bridge comment="Z2 Ofis: SCADA"
/ip address add address=10.3.32.3/24 interface=vlan-232
/interface vrrp add name=vrrp-232 interface=vlan-232 vrid=63 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.32.1/32 interface=vrrp-232
/interface list member add list=LAN interface=vlan-232
/interface list member add list=LAN interface=vrrp-232
/ip pool add name=pool-232 ranges=10.3.32.50-10.3.32.249
/ip dhcp-server add name=dhcp-232 interface=vrrp-232 address-pool=pool-232 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.32.0/24 gateway=10.3.32.1 dns-server=10.3.32.1 ntp-server=10.3.32.2,10.3.32.3
/interface vlan add name=vlan-281 vlan-id=281 interface=bridge comment="Z2 Ofis: Tenant 1"
/ip address add address=10.3.160.3/24 interface=vlan-281
/interface vrrp add name=vrrp-281 interface=vlan-281 vrid=64 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.160.1/32 interface=vrrp-281
/interface list member add list=LAN interface=vlan-281
/interface list member add list=LAN interface=vrrp-281
/ip pool add name=pool-281 ranges=10.3.160.50-10.3.160.249
/ip dhcp-server add name=dhcp-281 interface=vrrp-281 address-pool=pool-281 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.160.0/24 gateway=10.3.160.1 dns-server=10.3.160.1 ntp-server=10.3.160.2,10.3.160.3
/interface vlan add name=vlan-282 vlan-id=282 interface=bridge comment="Z2 Ofis: Tenant 2"
/ip address add address=10.3.168.3/24 interface=vlan-282
/interface vrrp add name=vrrp-282 interface=vlan-282 vrid=65 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.168.1/32 interface=vrrp-282
/interface list member add list=LAN interface=vlan-282
/interface list member add list=LAN interface=vrrp-282
/ip pool add name=pool-282 ranges=10.3.168.50-10.3.168.249
/ip dhcp-server add name=dhcp-282 interface=vrrp-282 address-pool=pool-282 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.168.0/24 gateway=10.3.168.1 dns-server=10.3.168.1 ntp-server=10.3.168.2,10.3.168.3
/interface vlan add name=vlan-283 vlan-id=283 interface=bridge comment="Z2 Ofis: Tenant 3"
/ip address add address=10.3.176.3/24 interface=vlan-283
/interface vrrp add name=vrrp-283 interface=vlan-283 vrid=66 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.176.1/32 interface=vrrp-283
/interface list member add list=LAN interface=vlan-283
/interface list member add list=LAN interface=vrrp-283
/ip pool add name=pool-283 ranges=10.3.176.50-10.3.176.249
/ip dhcp-server add name=dhcp-283 interface=vrrp-283 address-pool=pool-283 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.176.0/24 gateway=10.3.176.1 dns-server=10.3.176.1 ntp-server=10.3.176.2,10.3.176.3
/interface vlan add name=vlan-284 vlan-id=284 interface=bridge comment="Z2 Ofis: Tenant 4"
/ip address add address=10.3.184.3/24 interface=vlan-284
/interface vrrp add name=vrrp-284 interface=vlan-284 vrid=67 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.184.1/32 interface=vrrp-284
/interface list member add list=LAN interface=vlan-284
/interface list member add list=LAN interface=vrrp-284
/ip pool add name=pool-284 ranges=10.3.184.50-10.3.184.249
/ip dhcp-server add name=dhcp-284 interface=vrrp-284 address-pool=pool-284 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.184.0/24 gateway=10.3.184.1 dns-server=10.3.184.1 ntp-server=10.3.184.2,10.3.184.3
/interface vlan add name=vlan-285 vlan-id=285 interface=bridge comment="Z2 Ofis: Tenant 5"
/ip address add address=10.3.192.3/24 interface=vlan-285
/interface vrrp add name=vrrp-285 interface=vlan-285 vrid=68 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.192.1/32 interface=vrrp-285
/interface list member add list=LAN interface=vlan-285
/interface list member add list=LAN interface=vrrp-285
/ip pool add name=pool-285 ranges=10.3.192.50-10.3.192.249
/ip dhcp-server add name=dhcp-285 interface=vrrp-285 address-pool=pool-285 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.192.0/24 gateway=10.3.192.1 dns-server=10.3.192.1 ntp-server=10.3.192.2,10.3.192.3
/interface vlan add name=vlan-286 vlan-id=286 interface=bridge comment="Z2 Ofis: Tenant 6"
/ip address add address=10.3.200.3/24 interface=vlan-286
/interface vrrp add name=vrrp-286 interface=vlan-286 vrid=69 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.200.1/32 interface=vrrp-286
/interface list member add list=LAN interface=vlan-286
/interface list member add list=LAN interface=vrrp-286
/ip pool add name=pool-286 ranges=10.3.200.50-10.3.200.249
/ip dhcp-server add name=dhcp-286 interface=vrrp-286 address-pool=pool-286 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.200.0/24 gateway=10.3.200.1 dns-server=10.3.200.1 ntp-server=10.3.200.2,10.3.200.3
/interface vlan add name=vlan-287 vlan-id=287 interface=bridge comment="Z2 Ofis: Tenant 7"
/ip address add address=10.3.208.3/24 interface=vlan-287
/interface vrrp add name=vrrp-287 interface=vlan-287 vrid=70 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.208.1/32 interface=vrrp-287
/interface list member add list=LAN interface=vlan-287
/interface list member add list=LAN interface=vrrp-287
/ip pool add name=pool-287 ranges=10.3.208.50-10.3.208.249
/ip dhcp-server add name=dhcp-287 interface=vrrp-287 address-pool=pool-287 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.208.0/24 gateway=10.3.208.1 dns-server=10.3.208.1 ntp-server=10.3.208.2,10.3.208.3
/interface vlan add name=vlan-288 vlan-id=288 interface=bridge comment="Z2 Ofis: Tenant 8"
/ip address add address=10.3.216.3/24 interface=vlan-288
/interface vrrp add name=vrrp-288 interface=vlan-288 vrid=71 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.216.1/32 interface=vrrp-288
/interface list member add list=LAN interface=vlan-288
/interface list member add list=LAN interface=vrrp-288
/ip pool add name=pool-288 ranges=10.3.216.50-10.3.216.249
/ip dhcp-server add name=dhcp-288 interface=vrrp-288 address-pool=pool-288 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.216.0/24 gateway=10.3.216.1 dns-server=10.3.216.1 ntp-server=10.3.216.2,10.3.216.3
/interface vlan add name=vlan-289 vlan-id=289 interface=bridge comment="Z2 Ofis: Tenant 9"
/ip address add address=10.3.224.3/24 interface=vlan-289
/interface vrrp add name=vrrp-289 interface=vlan-289 vrid=72 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.224.1/32 interface=vrrp-289
/interface list member add list=LAN interface=vlan-289
/interface list member add list=LAN interface=vrrp-289
/ip pool add name=pool-289 ranges=10.3.224.50-10.3.224.249
/ip dhcp-server add name=dhcp-289 interface=vrrp-289 address-pool=pool-289 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.224.0/24 gateway=10.3.224.1 dns-server=10.3.224.1 ntp-server=10.3.224.2,10.3.224.3
/interface vlan add name=vlan-290 vlan-id=290 interface=bridge comment="Z2 Ofis: Tenant 10"
/ip address add address=10.3.232.3/24 interface=vlan-290
/interface vrrp add name=vrrp-290 interface=vlan-290 vrid=73 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.3.232.1/32 interface=vrrp-290
/interface list member add list=LAN interface=vlan-290
/interface list member add list=LAN interface=vrrp-290
/ip pool add name=pool-290 ranges=10.3.232.50-10.3.232.249
/ip dhcp-server add name=dhcp-290 interface=vrrp-290 address-pool=pool-290 lease-time=12h disabled=no
/ip dhcp-server network add address=10.3.232.0/24 gateway=10.3.232.1 dns-server=10.3.232.1 ntp-server=10.3.232.2,10.3.232.3
/interface vlan add name=vlan-301 vlan-id=301 interface=bridge comment="Z3 Holodilnik: Mgmt"
/ip address add address=10.4.0.3/24 interface=vlan-301
/interface vrrp add name=vrrp-301 interface=vlan-301 vrid=101 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.0.1/32 interface=vrrp-301
/interface list member add list=LAN interface=vlan-301
/interface list member add list=LAN interface=vrrp-301
/ip pool add name=pool-301 ranges=10.4.0.50-10.4.0.249
/ip dhcp-server add name=dhcp-301 interface=vrrp-301 address-pool=pool-301 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.0.0/24 gateway=10.4.0.1 dns-server=10.4.0.1 ntp-server=10.4.0.2,10.4.0.3
/interface vlan add name=vlan-302 vlan-id=302 interface=bridge comment="Z3 Holodilnik: Servers"
/ip address add address=10.4.2.3/24 interface=vlan-302
/interface vrrp add name=vrrp-302 interface=vlan-302 vrid=102 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.2.1/32 interface=vrrp-302
/interface list member add list=LAN interface=vlan-302
/interface list member add list=LAN interface=vrrp-302
/ip pool add name=pool-302 ranges=10.4.2.50-10.4.2.249
/ip dhcp-server add name=dhcp-302 interface=vrrp-302 address-pool=pool-302 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.2.0/24 gateway=10.4.2.1 dns-server=10.4.2.1 ntp-server=10.4.2.2,10.4.2.3
/interface vlan add name=vlan-303 vlan-id=303 interface=bridge comment="Z3 Holodilnik: IPMI"
/ip address add address=10.4.3.3/24 interface=vlan-303
/interface vrrp add name=vrrp-303 interface=vlan-303 vrid=103 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.3.1/32 interface=vrrp-303
/interface list member add list=LAN interface=vlan-303
/interface list member add list=LAN interface=vrrp-303
/interface vlan add name=vlan-305 vlan-id=305 interface=bridge comment="Z3 Holodilnik: AdminPC"
/ip address add address=10.4.5.3/24 interface=vlan-305
/interface vrrp add name=vrrp-305 interface=vlan-305 vrid=104 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.5.1/32 interface=vrrp-305
/interface list member add list=LAN interface=vlan-305
/interface list member add list=LAN interface=vrrp-305
/ip pool add name=pool-305 ranges=10.4.5.50-10.4.5.249
/ip dhcp-server add name=dhcp-305 interface=vrrp-305 address-pool=pool-305 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.5.0/24 gateway=10.4.5.1 dns-server=10.4.5.1 ntp-server=10.4.5.2,10.4.5.3
/interface vlan add name=vlan-310 vlan-id=310 interface=bridge comment="Z3 Holodilnik: StaffPC"
/ip address add address=10.4.10.3/24 interface=vlan-310
/interface vrrp add name=vrrp-310 interface=vlan-310 vrid=105 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.10.1/32 interface=vrrp-310
/interface list member add list=LAN interface=vlan-310
/interface list member add list=LAN interface=vrrp-310
/ip pool add name=pool-310 ranges=10.4.10.50-10.4.10.249
/ip dhcp-server add name=dhcp-310 interface=vrrp-310 address-pool=pool-310 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.10.0/24 gateway=10.4.10.1 dns-server=10.4.10.1 ntp-server=10.4.10.2,10.4.10.3
/interface vlan add name=vlan-312 vlan-id=312 interface=bridge comment="Z3 Holodilnik: VoIP"
/ip address add address=10.4.12.3/24 interface=vlan-312
/interface vrrp add name=vrrp-312 interface=vlan-312 vrid=106 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.12.1/32 interface=vrrp-312
/interface list member add list=LAN interface=vlan-312
/interface list member add list=LAN interface=vrrp-312
/ip pool add name=pool-312 ranges=10.4.12.50-10.4.12.249
/ip dhcp-server add name=dhcp-312 interface=vrrp-312 address-pool=pool-312 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.12.0/24 gateway=10.4.12.1 dns-server=10.4.12.1 ntp-server=10.4.12.2,10.4.12.3
/interface vlan add name=vlan-313 vlan-id=313 interface=bridge comment="Z3 Holodilnik: Printers"
/ip address add address=10.4.13.3/24 interface=vlan-313
/interface vrrp add name=vrrp-313 interface=vlan-313 vrid=107 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.13.1/32 interface=vrrp-313
/interface list member add list=LAN interface=vlan-313
/interface list member add list=LAN interface=vrrp-313
/ip pool add name=pool-313 ranges=10.4.13.50-10.4.13.249
/ip dhcp-server add name=dhcp-313 interface=vrrp-313 address-pool=pool-313 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.13.0/24 gateway=10.4.13.1 dns-server=10.4.13.1 ntp-server=10.4.13.2,10.4.13.3
/interface vlan add name=vlan-314 vlan-id=314 interface=bridge comment="Z3 Holodilnik: IPTV"
/ip address add address=10.4.14.3/24 interface=vlan-314
/interface vrrp add name=vrrp-314 interface=vlan-314 vrid=108 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.14.1/32 interface=vrrp-314
/interface list member add list=LAN interface=vlan-314
/interface list member add list=LAN interface=vrrp-314
/ip pool add name=pool-314 ranges=10.4.14.50-10.4.14.249
/ip dhcp-server add name=dhcp-314 interface=vrrp-314 address-pool=pool-314 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.14.0/24 gateway=10.4.14.1 dns-server=10.4.14.1 ntp-server=10.4.14.2,10.4.14.3
/interface vlan add name=vlan-320 vlan-id=320 interface=bridge comment="Z3 Holodilnik: TestSrv"
/ip address add address=10.4.20.3/24 interface=vlan-320
/interface vrrp add name=vrrp-320 interface=vlan-320 vrid=109 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.20.1/32 interface=vrrp-320
/interface list member add list=LAN interface=vlan-320
/interface list member add list=LAN interface=vrrp-320
/ip pool add name=pool-320 ranges=10.4.20.50-10.4.20.249
/ip dhcp-server add name=dhcp-320 interface=vrrp-320 address-pool=pool-320 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.20.0/24 gateway=10.4.20.1 dns-server=10.4.20.1 ntp-server=10.4.20.2,10.4.20.3
/interface vlan add name=vlan-321 vlan-id=321 interface=bridge comment="Z3 Holodilnik: TestPC"
/ip address add address=10.4.21.3/24 interface=vlan-321
/interface vrrp add name=vrrp-321 interface=vlan-321 vrid=110 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.21.1/32 interface=vrrp-321
/interface list member add list=LAN interface=vlan-321
/interface list member add list=LAN interface=vrrp-321
/ip pool add name=pool-321 ranges=10.4.21.50-10.4.21.249
/ip dhcp-server add name=dhcp-321 interface=vrrp-321 address-pool=pool-321 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.21.0/24 gateway=10.4.21.1 dns-server=10.4.21.1 ntp-server=10.4.21.2,10.4.21.3
/interface vlan add name=vlan-330 vlan-id=330 interface=bridge comment="Z3 Holodilnik: CCTV"
/ip address add address=10.4.30.3/24 interface=vlan-330
/interface vrrp add name=vrrp-330 interface=vlan-330 vrid=111 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.30.1/32 interface=vrrp-330
/interface list member add list=LAN interface=vlan-330
/interface list member add list=LAN interface=vrrp-330
/ip pool add name=pool-330 ranges=10.4.30.50-10.4.30.249
/ip dhcp-server add name=dhcp-330 interface=vrrp-330 address-pool=pool-330 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.30.0/24 gateway=10.4.30.1 dns-server=10.4.30.1 ntp-server=10.4.30.2,10.4.30.3
/interface vlan add name=vlan-331 vlan-id=331 interface=bridge comment="Z3 Holodilnik: SKUD"
/ip address add address=10.4.31.3/24 interface=vlan-331
/interface vrrp add name=vrrp-331 interface=vlan-331 vrid=112 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.31.1/32 interface=vrrp-331
/interface list member add list=LAN interface=vlan-331
/interface list member add list=LAN interface=vrrp-331
/ip pool add name=pool-331 ranges=10.4.31.50-10.4.31.249
/ip dhcp-server add name=dhcp-331 interface=vrrp-331 address-pool=pool-331 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.31.0/24 gateway=10.4.31.1 dns-server=10.4.31.1 ntp-server=10.4.31.2,10.4.31.3
/interface vlan add name=vlan-332 vlan-id=332 interface=bridge comment="Z3 Holodilnik: SCADA"
/ip address add address=10.4.32.3/24 interface=vlan-332
/interface vrrp add name=vrrp-332 interface=vlan-332 vrid=113 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.32.1/32 interface=vrrp-332
/interface list member add list=LAN interface=vlan-332
/interface list member add list=LAN interface=vrrp-332
/ip pool add name=pool-332 ranges=10.4.32.50-10.4.32.249
/ip dhcp-server add name=dhcp-332 interface=vrrp-332 address-pool=pool-332 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.32.0/24 gateway=10.4.32.1 dns-server=10.4.32.1 ntp-server=10.4.32.2,10.4.32.3
/interface vlan add name=vlan-381 vlan-id=381 interface=bridge comment="Z3 Holodilnik: Tenant 1"
/ip address add address=10.4.160.3/24 interface=vlan-381
/interface vrrp add name=vrrp-381 interface=vlan-381 vrid=114 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.160.1/32 interface=vrrp-381
/interface list member add list=LAN interface=vlan-381
/interface list member add list=LAN interface=vrrp-381
/ip pool add name=pool-381 ranges=10.4.160.50-10.4.160.249
/ip dhcp-server add name=dhcp-381 interface=vrrp-381 address-pool=pool-381 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.160.0/24 gateway=10.4.160.1 dns-server=10.4.160.1 ntp-server=10.4.160.2,10.4.160.3
/interface vlan add name=vlan-382 vlan-id=382 interface=bridge comment="Z3 Holodilnik: Tenant 2"
/ip address add address=10.4.168.3/24 interface=vlan-382
/interface vrrp add name=vrrp-382 interface=vlan-382 vrid=115 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.168.1/32 interface=vrrp-382
/interface list member add list=LAN interface=vlan-382
/interface list member add list=LAN interface=vrrp-382
/ip pool add name=pool-382 ranges=10.4.168.50-10.4.168.249
/ip dhcp-server add name=dhcp-382 interface=vrrp-382 address-pool=pool-382 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.168.0/24 gateway=10.4.168.1 dns-server=10.4.168.1 ntp-server=10.4.168.2,10.4.168.3
/interface vlan add name=vlan-383 vlan-id=383 interface=bridge comment="Z3 Holodilnik: Tenant 3"
/ip address add address=10.4.176.3/24 interface=vlan-383
/interface vrrp add name=vrrp-383 interface=vlan-383 vrid=116 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.176.1/32 interface=vrrp-383
/interface list member add list=LAN interface=vlan-383
/interface list member add list=LAN interface=vrrp-383
/ip pool add name=pool-383 ranges=10.4.176.50-10.4.176.249
/ip dhcp-server add name=dhcp-383 interface=vrrp-383 address-pool=pool-383 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.176.0/24 gateway=10.4.176.1 dns-server=10.4.176.1 ntp-server=10.4.176.2,10.4.176.3
/interface vlan add name=vlan-384 vlan-id=384 interface=bridge comment="Z3 Holodilnik: Tenant 4"
/ip address add address=10.4.184.3/24 interface=vlan-384
/interface vrrp add name=vrrp-384 interface=vlan-384 vrid=117 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.184.1/32 interface=vrrp-384
/interface list member add list=LAN interface=vlan-384
/interface list member add list=LAN interface=vrrp-384
/ip pool add name=pool-384 ranges=10.4.184.50-10.4.184.249
/ip dhcp-server add name=dhcp-384 interface=vrrp-384 address-pool=pool-384 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.184.0/24 gateway=10.4.184.1 dns-server=10.4.184.1 ntp-server=10.4.184.2,10.4.184.3
/interface vlan add name=vlan-385 vlan-id=385 interface=bridge comment="Z3 Holodilnik: Tenant 5"
/ip address add address=10.4.192.3/24 interface=vlan-385
/interface vrrp add name=vrrp-385 interface=vlan-385 vrid=118 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.192.1/32 interface=vrrp-385
/interface list member add list=LAN interface=vlan-385
/interface list member add list=LAN interface=vrrp-385
/ip pool add name=pool-385 ranges=10.4.192.50-10.4.192.249
/ip dhcp-server add name=dhcp-385 interface=vrrp-385 address-pool=pool-385 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.192.0/24 gateway=10.4.192.1 dns-server=10.4.192.1 ntp-server=10.4.192.2,10.4.192.3
/interface vlan add name=vlan-386 vlan-id=386 interface=bridge comment="Z3 Holodilnik: Tenant 6"
/ip address add address=10.4.200.3/24 interface=vlan-386
/interface vrrp add name=vrrp-386 interface=vlan-386 vrid=119 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.200.1/32 interface=vrrp-386
/interface list member add list=LAN interface=vlan-386
/interface list member add list=LAN interface=vrrp-386
/ip pool add name=pool-386 ranges=10.4.200.50-10.4.200.249
/ip dhcp-server add name=dhcp-386 interface=vrrp-386 address-pool=pool-386 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.200.0/24 gateway=10.4.200.1 dns-server=10.4.200.1 ntp-server=10.4.200.2,10.4.200.3
/interface vlan add name=vlan-387 vlan-id=387 interface=bridge comment="Z3 Holodilnik: Tenant 7"
/ip address add address=10.4.208.3/24 interface=vlan-387
/interface vrrp add name=vrrp-387 interface=vlan-387 vrid=120 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.208.1/32 interface=vrrp-387
/interface list member add list=LAN interface=vlan-387
/interface list member add list=LAN interface=vrrp-387
/ip pool add name=pool-387 ranges=10.4.208.50-10.4.208.249
/ip dhcp-server add name=dhcp-387 interface=vrrp-387 address-pool=pool-387 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.208.0/24 gateway=10.4.208.1 dns-server=10.4.208.1 ntp-server=10.4.208.2,10.4.208.3
/interface vlan add name=vlan-388 vlan-id=388 interface=bridge comment="Z3 Holodilnik: Tenant 8"
/ip address add address=10.4.216.3/24 interface=vlan-388
/interface vrrp add name=vrrp-388 interface=vlan-388 vrid=121 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.216.1/32 interface=vrrp-388
/interface list member add list=LAN interface=vlan-388
/interface list member add list=LAN interface=vrrp-388
/ip pool add name=pool-388 ranges=10.4.216.50-10.4.216.249
/ip dhcp-server add name=dhcp-388 interface=vrrp-388 address-pool=pool-388 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.216.0/24 gateway=10.4.216.1 dns-server=10.4.216.1 ntp-server=10.4.216.2,10.4.216.3
/interface vlan add name=vlan-389 vlan-id=389 interface=bridge comment="Z3 Holodilnik: Tenant 9"
/ip address add address=10.4.224.3/24 interface=vlan-389
/interface vrrp add name=vrrp-389 interface=vlan-389 vrid=122 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.224.1/32 interface=vrrp-389
/interface list member add list=LAN interface=vlan-389
/interface list member add list=LAN interface=vrrp-389
/ip pool add name=pool-389 ranges=10.4.224.50-10.4.224.249
/ip dhcp-server add name=dhcp-389 interface=vrrp-389 address-pool=pool-389 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.224.0/24 gateway=10.4.224.1 dns-server=10.4.224.1 ntp-server=10.4.224.2,10.4.224.3
/interface vlan add name=vlan-390 vlan-id=390 interface=bridge comment="Z3 Holodilnik: Tenant 10"
/ip address add address=10.4.232.3/24 interface=vlan-390
/interface vrrp add name=vrrp-390 interface=vlan-390 vrid=123 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.4.232.1/32 interface=vrrp-390
/interface list member add list=LAN interface=vlan-390
/interface list member add list=LAN interface=vrrp-390
/ip pool add name=pool-390 ranges=10.4.232.50-10.4.232.249
/ip dhcp-server add name=dhcp-390 interface=vrrp-390 address-pool=pool-390 lease-time=12h disabled=no
/ip dhcp-server network add address=10.4.232.0/24 gateway=10.4.232.1 dns-server=10.4.232.1 ntp-server=10.4.232.2,10.4.232.3
/interface vlan add name=vlan-401 vlan-id=401 interface=bridge comment="Z4 Suhoi: Mgmt"
/ip address add address=10.5.0.3/24 interface=vlan-401
/interface vrrp add name=vrrp-401 interface=vlan-401 vrid=131 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.0.1/32 interface=vrrp-401
/interface list member add list=LAN interface=vlan-401
/interface list member add list=LAN interface=vrrp-401
/ip pool add name=pool-401 ranges=10.5.0.50-10.5.0.249
/ip dhcp-server add name=dhcp-401 interface=vrrp-401 address-pool=pool-401 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.0.0/24 gateway=10.5.0.1 dns-server=10.5.0.1 ntp-server=10.5.0.2,10.5.0.3
/interface vlan add name=vlan-402 vlan-id=402 interface=bridge comment="Z4 Suhoi: Servers"
/ip address add address=10.5.2.3/24 interface=vlan-402
/interface vrrp add name=vrrp-402 interface=vlan-402 vrid=132 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.2.1/32 interface=vrrp-402
/interface list member add list=LAN interface=vlan-402
/interface list member add list=LAN interface=vrrp-402
/ip pool add name=pool-402 ranges=10.5.2.50-10.5.2.249
/ip dhcp-server add name=dhcp-402 interface=vrrp-402 address-pool=pool-402 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.2.0/24 gateway=10.5.2.1 dns-server=10.5.2.1 ntp-server=10.5.2.2,10.5.2.3
/interface vlan add name=vlan-403 vlan-id=403 interface=bridge comment="Z4 Suhoi: IPMI"
/ip address add address=10.5.3.3/24 interface=vlan-403
/interface vrrp add name=vrrp-403 interface=vlan-403 vrid=133 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.3.1/32 interface=vrrp-403
/interface list member add list=LAN interface=vlan-403
/interface list member add list=LAN interface=vrrp-403
/interface vlan add name=vlan-405 vlan-id=405 interface=bridge comment="Z4 Suhoi: AdminPC"
/ip address add address=10.5.5.3/24 interface=vlan-405
/interface vrrp add name=vrrp-405 interface=vlan-405 vrid=134 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.5.1/32 interface=vrrp-405
/interface list member add list=LAN interface=vlan-405
/interface list member add list=LAN interface=vrrp-405
/ip pool add name=pool-405 ranges=10.5.5.50-10.5.5.249
/ip dhcp-server add name=dhcp-405 interface=vrrp-405 address-pool=pool-405 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.5.0/24 gateway=10.5.5.1 dns-server=10.5.5.1 ntp-server=10.5.5.2,10.5.5.3
/interface vlan add name=vlan-410 vlan-id=410 interface=bridge comment="Z4 Suhoi: StaffPC"
/ip address add address=10.5.10.3/24 interface=vlan-410
/interface vrrp add name=vrrp-410 interface=vlan-410 vrid=135 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.10.1/32 interface=vrrp-410
/interface list member add list=LAN interface=vlan-410
/interface list member add list=LAN interface=vrrp-410
/ip pool add name=pool-410 ranges=10.5.10.50-10.5.10.249
/ip dhcp-server add name=dhcp-410 interface=vrrp-410 address-pool=pool-410 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.10.0/24 gateway=10.5.10.1 dns-server=10.5.10.1 ntp-server=10.5.10.2,10.5.10.3
/interface vlan add name=vlan-412 vlan-id=412 interface=bridge comment="Z4 Suhoi: VoIP"
/ip address add address=10.5.12.3/24 interface=vlan-412
/interface vrrp add name=vrrp-412 interface=vlan-412 vrid=136 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.12.1/32 interface=vrrp-412
/interface list member add list=LAN interface=vlan-412
/interface list member add list=LAN interface=vrrp-412
/ip pool add name=pool-412 ranges=10.5.12.50-10.5.12.249
/ip dhcp-server add name=dhcp-412 interface=vrrp-412 address-pool=pool-412 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.12.0/24 gateway=10.5.12.1 dns-server=10.5.12.1 ntp-server=10.5.12.2,10.5.12.3
/interface vlan add name=vlan-413 vlan-id=413 interface=bridge comment="Z4 Suhoi: Printers"
/ip address add address=10.5.13.3/24 interface=vlan-413
/interface vrrp add name=vrrp-413 interface=vlan-413 vrid=137 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.13.1/32 interface=vrrp-413
/interface list member add list=LAN interface=vlan-413
/interface list member add list=LAN interface=vrrp-413
/ip pool add name=pool-413 ranges=10.5.13.50-10.5.13.249
/ip dhcp-server add name=dhcp-413 interface=vrrp-413 address-pool=pool-413 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.13.0/24 gateway=10.5.13.1 dns-server=10.5.13.1 ntp-server=10.5.13.2,10.5.13.3
/interface vlan add name=vlan-414 vlan-id=414 interface=bridge comment="Z4 Suhoi: IPTV"
/ip address add address=10.5.14.3/24 interface=vlan-414
/interface vrrp add name=vrrp-414 interface=vlan-414 vrid=138 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.14.1/32 interface=vrrp-414
/interface list member add list=LAN interface=vlan-414
/interface list member add list=LAN interface=vrrp-414
/ip pool add name=pool-414 ranges=10.5.14.50-10.5.14.249
/ip dhcp-server add name=dhcp-414 interface=vrrp-414 address-pool=pool-414 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.14.0/24 gateway=10.5.14.1 dns-server=10.5.14.1 ntp-server=10.5.14.2,10.5.14.3
/interface vlan add name=vlan-420 vlan-id=420 interface=bridge comment="Z4 Suhoi: TestSrv"
/ip address add address=10.5.20.3/24 interface=vlan-420
/interface vrrp add name=vrrp-420 interface=vlan-420 vrid=139 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.20.1/32 interface=vrrp-420
/interface list member add list=LAN interface=vlan-420
/interface list member add list=LAN interface=vrrp-420
/ip pool add name=pool-420 ranges=10.5.20.50-10.5.20.249
/ip dhcp-server add name=dhcp-420 interface=vrrp-420 address-pool=pool-420 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.20.0/24 gateway=10.5.20.1 dns-server=10.5.20.1 ntp-server=10.5.20.2,10.5.20.3
/interface vlan add name=vlan-421 vlan-id=421 interface=bridge comment="Z4 Suhoi: TestPC"
/ip address add address=10.5.21.3/24 interface=vlan-421
/interface vrrp add name=vrrp-421 interface=vlan-421 vrid=140 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.21.1/32 interface=vrrp-421
/interface list member add list=LAN interface=vlan-421
/interface list member add list=LAN interface=vrrp-421
/ip pool add name=pool-421 ranges=10.5.21.50-10.5.21.249
/ip dhcp-server add name=dhcp-421 interface=vrrp-421 address-pool=pool-421 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.21.0/24 gateway=10.5.21.1 dns-server=10.5.21.1 ntp-server=10.5.21.2,10.5.21.3
/interface vlan add name=vlan-430 vlan-id=430 interface=bridge comment="Z4 Suhoi: CCTV"
/ip address add address=10.5.30.3/24 interface=vlan-430
/interface vrrp add name=vrrp-430 interface=vlan-430 vrid=141 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.30.1/32 interface=vrrp-430
/interface list member add list=LAN interface=vlan-430
/interface list member add list=LAN interface=vrrp-430
/ip pool add name=pool-430 ranges=10.5.30.50-10.5.30.249
/ip dhcp-server add name=dhcp-430 interface=vrrp-430 address-pool=pool-430 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.30.0/24 gateway=10.5.30.1 dns-server=10.5.30.1 ntp-server=10.5.30.2,10.5.30.3
/interface vlan add name=vlan-431 vlan-id=431 interface=bridge comment="Z4 Suhoi: SKUD"
/ip address add address=10.5.31.3/24 interface=vlan-431
/interface vrrp add name=vrrp-431 interface=vlan-431 vrid=142 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.31.1/32 interface=vrrp-431
/interface list member add list=LAN interface=vlan-431
/interface list member add list=LAN interface=vrrp-431
/ip pool add name=pool-431 ranges=10.5.31.50-10.5.31.249
/ip dhcp-server add name=dhcp-431 interface=vrrp-431 address-pool=pool-431 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.31.0/24 gateway=10.5.31.1 dns-server=10.5.31.1 ntp-server=10.5.31.2,10.5.31.3
/interface vlan add name=vlan-432 vlan-id=432 interface=bridge comment="Z4 Suhoi: SCADA"
/ip address add address=10.5.32.3/24 interface=vlan-432
/interface vrrp add name=vrrp-432 interface=vlan-432 vrid=143 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.32.1/32 interface=vrrp-432
/interface list member add list=LAN interface=vlan-432
/interface list member add list=LAN interface=vrrp-432
/ip pool add name=pool-432 ranges=10.5.32.50-10.5.32.249
/ip dhcp-server add name=dhcp-432 interface=vrrp-432 address-pool=pool-432 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.32.0/24 gateway=10.5.32.1 dns-server=10.5.32.1 ntp-server=10.5.32.2,10.5.32.3
/interface vlan add name=vlan-481 vlan-id=481 interface=bridge comment="Z4 Suhoi: Tenant 1"
/ip address add address=10.5.160.3/24 interface=vlan-481
/interface vrrp add name=vrrp-481 interface=vlan-481 vrid=144 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.160.1/32 interface=vrrp-481
/interface list member add list=LAN interface=vlan-481
/interface list member add list=LAN interface=vrrp-481
/ip pool add name=pool-481 ranges=10.5.160.50-10.5.160.249
/ip dhcp-server add name=dhcp-481 interface=vrrp-481 address-pool=pool-481 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.160.0/24 gateway=10.5.160.1 dns-server=10.5.160.1 ntp-server=10.5.160.2,10.5.160.3
/interface vlan add name=vlan-482 vlan-id=482 interface=bridge comment="Z4 Suhoi: Tenant 2"
/ip address add address=10.5.168.3/24 interface=vlan-482
/interface vrrp add name=vrrp-482 interface=vlan-482 vrid=145 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.168.1/32 interface=vrrp-482
/interface list member add list=LAN interface=vlan-482
/interface list member add list=LAN interface=vrrp-482
/ip pool add name=pool-482 ranges=10.5.168.50-10.5.168.249
/ip dhcp-server add name=dhcp-482 interface=vrrp-482 address-pool=pool-482 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.168.0/24 gateway=10.5.168.1 dns-server=10.5.168.1 ntp-server=10.5.168.2,10.5.168.3
/interface vlan add name=vlan-483 vlan-id=483 interface=bridge comment="Z4 Suhoi: Tenant 3"
/ip address add address=10.5.176.3/24 interface=vlan-483
/interface vrrp add name=vrrp-483 interface=vlan-483 vrid=146 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.176.1/32 interface=vrrp-483
/interface list member add list=LAN interface=vlan-483
/interface list member add list=LAN interface=vrrp-483
/ip pool add name=pool-483 ranges=10.5.176.50-10.5.176.249
/ip dhcp-server add name=dhcp-483 interface=vrrp-483 address-pool=pool-483 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.176.0/24 gateway=10.5.176.1 dns-server=10.5.176.1 ntp-server=10.5.176.2,10.5.176.3
/interface vlan add name=vlan-484 vlan-id=484 interface=bridge comment="Z4 Suhoi: Tenant 4"
/ip address add address=10.5.184.3/24 interface=vlan-484
/interface vrrp add name=vrrp-484 interface=vlan-484 vrid=147 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.184.1/32 interface=vrrp-484
/interface list member add list=LAN interface=vlan-484
/interface list member add list=LAN interface=vrrp-484
/ip pool add name=pool-484 ranges=10.5.184.50-10.5.184.249
/ip dhcp-server add name=dhcp-484 interface=vrrp-484 address-pool=pool-484 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.184.0/24 gateway=10.5.184.1 dns-server=10.5.184.1 ntp-server=10.5.184.2,10.5.184.3
/interface vlan add name=vlan-485 vlan-id=485 interface=bridge comment="Z4 Suhoi: Tenant 5"
/ip address add address=10.5.192.3/24 interface=vlan-485
/interface vrrp add name=vrrp-485 interface=vlan-485 vrid=148 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.192.1/32 interface=vrrp-485
/interface list member add list=LAN interface=vlan-485
/interface list member add list=LAN interface=vrrp-485
/ip pool add name=pool-485 ranges=10.5.192.50-10.5.192.249
/ip dhcp-server add name=dhcp-485 interface=vrrp-485 address-pool=pool-485 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.192.0/24 gateway=10.5.192.1 dns-server=10.5.192.1 ntp-server=10.5.192.2,10.5.192.3
/interface vlan add name=vlan-486 vlan-id=486 interface=bridge comment="Z4 Suhoi: Tenant 6"
/ip address add address=10.5.200.3/24 interface=vlan-486
/interface vrrp add name=vrrp-486 interface=vlan-486 vrid=149 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.200.1/32 interface=vrrp-486
/interface list member add list=LAN interface=vlan-486
/interface list member add list=LAN interface=vrrp-486
/ip pool add name=pool-486 ranges=10.5.200.50-10.5.200.249
/ip dhcp-server add name=dhcp-486 interface=vrrp-486 address-pool=pool-486 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.200.0/24 gateway=10.5.200.1 dns-server=10.5.200.1 ntp-server=10.5.200.2,10.5.200.3
/interface vlan add name=vlan-487 vlan-id=487 interface=bridge comment="Z4 Suhoi: Tenant 7"
/ip address add address=10.5.208.3/24 interface=vlan-487
/interface vrrp add name=vrrp-487 interface=vlan-487 vrid=150 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.208.1/32 interface=vrrp-487
/interface list member add list=LAN interface=vlan-487
/interface list member add list=LAN interface=vrrp-487
/ip pool add name=pool-487 ranges=10.5.208.50-10.5.208.249
/ip dhcp-server add name=dhcp-487 interface=vrrp-487 address-pool=pool-487 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.208.0/24 gateway=10.5.208.1 dns-server=10.5.208.1 ntp-server=10.5.208.2,10.5.208.3
/interface vlan add name=vlan-488 vlan-id=488 interface=bridge comment="Z4 Suhoi: Tenant 8"
/ip address add address=10.5.216.3/24 interface=vlan-488
/interface vrrp add name=vrrp-488 interface=vlan-488 vrid=151 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.216.1/32 interface=vrrp-488
/interface list member add list=LAN interface=vlan-488
/interface list member add list=LAN interface=vrrp-488
/ip pool add name=pool-488 ranges=10.5.216.50-10.5.216.249
/ip dhcp-server add name=dhcp-488 interface=vrrp-488 address-pool=pool-488 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.216.0/24 gateway=10.5.216.1 dns-server=10.5.216.1 ntp-server=10.5.216.2,10.5.216.3
/interface vlan add name=vlan-489 vlan-id=489 interface=bridge comment="Z4 Suhoi: Tenant 9"
/ip address add address=10.5.224.3/24 interface=vlan-489
/interface vrrp add name=vrrp-489 interface=vlan-489 vrid=152 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.224.1/32 interface=vrrp-489
/interface list member add list=LAN interface=vlan-489
/interface list member add list=LAN interface=vrrp-489
/ip pool add name=pool-489 ranges=10.5.224.50-10.5.224.249
/ip dhcp-server add name=dhcp-489 interface=vrrp-489 address-pool=pool-489 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.224.0/24 gateway=10.5.224.1 dns-server=10.5.224.1 ntp-server=10.5.224.2,10.5.224.3
/interface vlan add name=vlan-490 vlan-id=490 interface=bridge comment="Z4 Suhoi: Tenant 10"
/ip address add address=10.5.232.3/24 interface=vlan-490
/interface vrrp add name=vrrp-490 interface=vlan-490 vrid=153 priority=100 preemption-mode=yes group-authority=vrrp-1099
/ip address add address=10.5.232.1/32 interface=vrrp-490
/interface list member add list=LAN interface=vlan-490
/interface list member add list=LAN interface=vrrp-490
/ip pool add name=pool-490 ranges=10.5.232.50-10.5.232.249
/ip dhcp-server add name=dhcp-490 interface=vrrp-490 address-pool=pool-490 lease-time=12h disabled=no
/ip dhcp-server network add address=10.5.232.0/24 gateway=10.5.232.1 dns-server=10.5.232.1 ntp-server=10.5.232.2,10.5.232.3
