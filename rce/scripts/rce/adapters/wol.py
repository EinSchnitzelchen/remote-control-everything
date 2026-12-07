"""Wake-on-LAN: send a magic packet to the device's MAC address."""
from __future__ import annotations

from .base import Action, BaseAdapter, Result


class Adapter(BaseAdapter):
    name = "wol"
    label = "Wake-on-LAN"
    import_check = "wakeonlan"
    maturity = "verified"          # woke a Telefunken TV from deep standby
    api_contract = ["wakeonlan:send_magic_packet(_, ip_address, port)"]

    def capabilities(self) -> list[Action]:
        return [Action("wake", "Send a Wake-on-LAN magic packet (device must have WoL enabled)")]

    async def do(self, action: str, args: list[str]) -> Result:
        if action != "wake":
            return self.unknown_action(action)
        if not self.device.mac:
            return Result(False, "no MAC address known for this device",
                          hint="run 'rce discover' while the device is on so its MAC gets recorded")
        self.require()
        from wakeonlan import send_magic_packet
        sent_to = []
        # Devices differ in what they listen for: limited broadcast, subnet broadcast, or a packet
        # sent straight to their last IP (some TVs); ports 9 and 7 are both common. Send them all.
        targets: list[tuple[str, int]] = [("255.255.255.255", 9), ("255.255.255.255", 7)]
        net = self.inventory.meta.get("network")
        if net:
            import ipaddress
            bcast = str(ipaddress.ip_network(net).broadcast_address)
            targets += [(bcast, 9), (bcast, 7)]
        if self.device.ip:
            targets += [(self.device.ip, 9), (self.device.ip, 7), (self.device.ip, 50)]
        try:
            for _ in range(3):
                for ip, port in targets:
                    send_magic_packet(self.device.mac, ip_address=ip, port=port)
            sent_to = [f"{ip}:{port}" for ip, port in targets]
        except Exception as exc:
            return Result(False, f"could not send magic packet: {exc}")
        return Result(True, f"magic packet sent to {self.device.mac}",
                      {"mac": self.device.mac, "targets": sent_to},
                      hint="If nothing happens, enable 'Wake on LAN' / 'Wake on Magic Packet' in the device's "
                           "network settings (TVs: often called 'Turn on via Wi-Fi' or 'Network standby').")
