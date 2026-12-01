"""Identification rules against evidence shapes we saw on a real home network."""
from rce.identify import identify
from rce.models import Host


def test_magentatv_is_android_tv_with_cast():
    h = Host(ip="192.168.178.23", mac="a8:71:16:98:fd:8a", hostnames=["tv"], alive=True)
    h.add("mdns", "service_type", "_androidtvremote2._tcp.local.", instance="tv", port=6466, props={})
    h.add("mdns", "service_type", "_googlecast._tcp.local.", instance="magentatv-one-8a99", port=8009, props={})
    h.add("ssdp", "manufacturer", "SkyworthDigital")
    h.add("ssdp", "modelName", "MagentaTV ONE")
    h.add("port", "open_port", "6466")
    h.add("port", "open_port", "8009")
    ident = identify(h)
    assert ident.device_class == "android_tv"
    assert ident.adapters[0] == "androidtv_remote"
    assert "cast" in ident.adapters
    assert ident.needs_pairing


def test_sony_bravia_beats_generic_dlna():
    h = Host(ip="192.168.178.26", mac="b0:68:e6:d6:ab:bf", hostnames=["TV"], alive=True)
    h.add("ssdp", "st", "urn:schemas-upnp-org:device:MediaRenderer:1")
    h.add("ssdp", "deviceType", "urn:schemas-upnp-org:device:MediaRenderer:1")
    h.add("ssdp", "manufacturer", "Sony")
    h.add("ssdp", "modelName", "BRAVIA 4K GB ATV3")
    h.add("mdns", "service_type", "_androidtvremote2._tcp.local.", instance="tv (2)", port=6466, props={})
    h.add("mdns", "service_type", "_googlecast._tcp.local.", instance="bravia", port=8009, props={})
    ident = identify(h)
    assert ident.device_class == "sony_tv"
    assert "androidtv_remote" in ident.adapters and "cast" in ident.adapters


def test_echo_show_is_amazon_echo_not_matter():
    h = Host(ip="192.168.178.116", mac="a8:e6:21:c5:ff:c1", hostnames=["Android-2.local"], alive=True,
             vendor="Amazon Technologies")
    h.add("mdns", "service_type", "_matter._tcp.local.", instance="A57C7795CD3584C3-0468", port=5540, props={})
    h.add("port", "open_port", "55443")
    h.add("port", "open_port", "8009")
    ident = identify(h)
    assert ident.device_class == "amazon_echo"
    assert "cast" not in ident.adapters      # port-only evidence must not add adapters
    assert ident.adapters == ["alexa"] and ident.needs_login     # cloud adapter; gated by consent, not by identify
    assert "cloud" in ident.note


def test_fritzbox_gateway():
    h = Host(ip="192.168.178.1", mac="04:b4:fe:d9:60:50", hostnames=["fritz.box"], alive=True, is_gateway=True,
             vendor="AVM Audiovisuelles Marketing und Computersysteme")
    h.add("ssdp", "st", "urn:schemas-upnp-org:device:fritzbox:1")
    h.add("port", "open_port", "49000")
    ident = identify(h)
    assert ident.device_class == "router"
    assert "fritz" in ident.adapters


def test_unknown_alive_host():
    h = Host(ip="192.168.178.51", mac="d0:27:00:13:0e:3e", alive=True)
    ident = identify(h)
    assert ident.device_class == "unknown"
    assert ident.adapters == []
    assert ident.note


def test_printer_from_mdns():
    h = Host(ip="192.168.178.118", mac="f8:25:51:4d:d3:1b", hostnames=["EPSON4DD31B.local"], alive=True,
             vendor="Seiko Epson")
    h.add("mdns", "service_type", "_printer._tcp.local.", instance="EPSON XP-2200", port=515, props={})
    h.add("mdns", "service_type", "_pdl-datastream._tcp.local.", instance="EPSON XP-2200", port=9100, props={})
    ident = identify(h)
    assert ident.device_class == "printer"
    assert ident.adapters == []


def test_telefunken_is_vestel_tv():
    """Real evidence from a Telefunken TV: Vestel OUI, ACCESS DLNA stack on 2870, SmartCenter on 56789."""
    h = Host(ip="192.168.178.184", mac="70:54:b4:3a:c0:89", hostnames=["TELEFUNKEN TV"], alive=True,
             vendor="Vestel Elektronik San ve Tic. A.S.")
    h.add("ssdp", "st", "urn:schemas-upnp-org:device:MediaRenderer:1")
    h.add("ssdp", "deviceType", "urn:schemas-upnp-org:device:MediaRenderer:1")
    h.add("ssdp", "manufacturer", "ACCESS CO., LTD.")
    h.add("ssdp", "friendlyName", "TELEFUNKEN TV", location="http://192.168.178.184:2870/dmr.xml")
    h.add("port", "open_port", "56789")
    h.add("port", "open_port", "56790")
    h.add("port", "open_port", "2870")
    ident = identify(h)
    assert ident.device_class == "vestel_tv"
    assert ident.adapters[0] == "vestel"
    assert "dlna" in ident.adapters and "wol" in ident.adapters


def test_shelly_from_mdns_instance_name():
    h = Host(ip="10.0.0.9", mac="34:94:54:aa:bb:cc", alive=True)
    h.add("mdns", "service_type", "_shelly._tcp.local.", instance="shellyplus1-aabbcc", port=80, props={"gen": "2"})
    ident = identify(h)
    assert ident.device_class == "shelly"
    assert ident.adapters == ["shelly"]
    assert ident.needs_pairing is False


def test_blink_module_is_not_an_echo():
    """Real device: Amazon MAC prefix, ports 443/8443, announces nothing. Its certificate says Blink."""
    h = Host(ip="192.168.178.86", mac="dc:a0:d0:f5:25:66", alive=True, vendor="Amazon Technologies")
    h.add("port", "open_port", "443")
    h.add("port", "open_port", "8443")
    h.add("tls", "tls_subject", "CN=lcc.immedia-semi.com", port=443)
    h.add("tls", "tls_subject", "O=Blink", port=443)
    ident = identify(h)
    assert ident.device_class == "blink" and ident.adapters == []
    assert "cloud" in ident.note
    plain = Host(ip="192.168.178.29", mac="b4:e4:54:62:9a:06", alive=True, vendor="Amazon Technologies")
    plain.add("port", "open_port", "55443")
    assert identify(plain).device_class == "amazon_echo"


def test_certificate_names_are_read_from_der():
    from rce.discovery.portprobe import subject_names
    der = (b"\x30\x82\x01\x00" + b"\x31\x0b\x30\x09\x06\x03\x55\x04\x06\x13\x02US"
           + b"\x31\x0e\x30\x0c\x06\x03\x55\x04\x0a\x0c\x05Blink"
           + b"\x31\x1d\x30\x1b\x06\x03\x55\x04\x03\x0c\x14lcc.immedia-semi.com"
           + b"\x06\x03\x55\x04\x03\xff\x05junk!")
    assert subject_names(der) == ["CN=lcc.immedia-semi.com", "O=Blink"]
    assert subject_names(b"") == [] and subject_names(b"\x55\x04\x03") == []


def test_open_modbus_port_marks_a_device_with_readable_values():
    h = Host(ip="192.168.178.77", mac="00:0a:5c:11:22:33", alive=True)
    h.add("port", "open_port", "502")
    ident = identify(h)
    assert ident.device_class == "modbus_device" and ident.adapters == []
    assert "rce panel" in ident.note
    h.add("mdns", "service_type", "_shelly._tcp.local.", instance="shellypro3em-aabbcc", port=80, props={})
    assert identify(h).device_class == "shelly"                 # a known product still wins over the bare port
