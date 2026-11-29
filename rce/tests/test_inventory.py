"""Inventory merge keeps ids stable and does not forget what a previous scan knew."""
from rce.inventory import Inventory


def test_merge_keeps_stronger_identification(inventory: Inventory, make_device):
    first = make_device(id="ewelink-1", name="eWeLink_10014a7dde", device_class="ewelink",
                        label="Sonoff / eWeLink device", confidence=0.9, controllable="no",
                        services=["_ewelink._tcp.local."], note="needs key")
    inventory.merge(first)
    inventory.save()

    weaker = make_device(id="smart-device-50", name="AltoBeam device 50", device_class="iot_unknown",
                         label="Smart device (unknown make)", confidence=0.3, controllable="no")
    merged = inventory.merge(weaker)
    assert merged.id == "ewelink-1"
    assert merged.device_class == "ewelink"
    assert merged.name == "eWeLink_10014a7dde"
    assert "_ewelink._tcp.local." in merged.services


def test_merge_upgrades_to_better_identification(inventory: Inventory, make_device):
    inventory.merge(make_device(id="unknown-23", name="Unknown device 23", device_class="unknown",
                                label="Unknown device", confidence=0.0, controllable="no"))
    better = make_device(id="tv", name="tv", device_class="android_tv", label="Android TV / Google TV",
                         confidence=0.95, controllable="pairing", adapter="androidtv_remote",
                         adapters=["androidtv_remote", "cast"])
    merged = inventory.merge(better)
    assert merged.id == "unknown-23"            # id stays stable by MAC
    assert merged.device_class == "android_tv"
    assert merged.adapters == ["androidtv_remote", "cast"]


def test_user_name_survives_rescan(inventory: Inventory, make_device):
    dev = inventory.merge(make_device(id="tv", name="tv"))
    dev.extra["user_name"] = "Wohnzimmer TV"
    rescanned = make_device(id="tv", name="tv")
    merged = inventory.merge(rescanned)
    assert merged.name == "Wohnzimmer TV"


def test_resolve_by_number_ip_and_name(inventory: Inventory, make_device):
    a = inventory.merge(make_device(id="tv", name="Living room TV", ip="10.0.0.5", mac="aa:aa:aa:aa:aa:01"))
    b = inventory.merge(make_device(id="lamp", name="Desk lamp", ip="10.0.0.6", mac="aa:aa:aa:aa:aa:02"))
    inventory.mark_seen([a.id, b.id])
    assert inventory.resolve("2") is b
    assert inventory.resolve("10.0.0.5") is a
    assert inventory.resolve("desk") is b
    assert inventory.resolve("aa:aa:aa:aa:aa:01") is a
    assert inventory.resolve("nothing") is None


def test_name_learned_from_vendor_account_survives_rescan(inventory: Inventory, make_device):
    dev = inventory.merge(make_device(id="ewelink-1", name="eWeLink_10014a7dde"))
    dev.extra["known_name"] = "Lichtschalter"
    dev.name = "Lichtschalter"
    merged = inventory.merge(make_device(id="ewelink-1", name="eWeLink_10014a7dde"))
    assert merged.name == "Lichtschalter"
    merged.extra["user_name"] = "Flur"                    # the user's own choice wins
    assert inventory.merge(make_device(id="ewelink-1", name="eWeLink_10014a7dde")).name == "Flur"
