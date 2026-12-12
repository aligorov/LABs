# CHR-NATIVE
/system identity set name=ISP3
/ip dns set allow-remote-requests=yes servers=1.1.1.1,8.8.8.8
/interface vlan add name=vlan2003 vlan-id=2003 interface=ether1 comment="ISP3 VLAN 2003 via SW-ISP -> CRS520"
/ip address add address=100.64.10.1/29 interface=vlan2003 comment="ISP3 Gateway"
:if ([:len [/ip dhcp-client find where interface="ether1"]] = 0) do={
  /ip dhcp-client add interface=ether1 add-default-route=yes use-peer-dns=yes disabled=no
} else={
  /ip dhcp-client set [find where interface="ether1"] add-default-route=yes use-peer-dns=yes disabled=no
}
:if ([:len [/interface list find where name="WAN"]] = 0) do={ /interface list add name=WAN }
/interface list member add list=WAN interface=ether1
/ip firewall nat add chain=srcnat out-interface-list=WAN action=masquerade comment="ISP3 NAT to Internet"
/ip route add dst-address=10.0.0.0/8 gateway=100.64.10.2 comment="Return route to CRS520 VIP"
