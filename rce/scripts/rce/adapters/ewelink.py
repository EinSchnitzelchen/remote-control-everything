"""Sonoff / eWeLink devices over the LAN (encrypted "LAN mode" and unencrypted DIY mode).

Protocol (community-documented, used by Home Assistant's SonoffLAN):
- the device announces `_ewelink._tcp.local.` with TXT id/type/encrypt/iv/data1..4 (its state)
- commands: POST http://ip:8081/zeroconf/<command> with {"sequence","deviceid","selfApikey","data"}
- when encrypt=true, `data` is AES-128-CBC with key = MD5(devicekey), random IV, both base64

The devicekey is issued at pairing and only the eWeLink account knows it: `rce login ewelink`
(user's own terminal, or the form in the phone remote) logs in once, downloads the device list with keys and stores the keys
and a cloud token, never the password. Everything afterwards is local.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import time
from typing import Any

from ..http import client as http_client
from .base import Action, Arg, BaseAdapter, Result

SERVICE = "_ewelink._tcp.local."


def encrypt_data(data: dict, devicekey: str) -> tuple[str, str]:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    plaintext = json.dumps(data, separators=(",", ":")).encode("utf-8")
    key = hashlib.md5(devicekey.encode("utf-8")).digest()
    iv = os.urandom(16)
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ciphertext = enc.update(padded) + enc.finalize()
    return base64.b64encode(ciphertext).decode(), base64.b64encode(iv).decode()


def decrypt_data(data_b64: str, iv_b64: str, devicekey: str) -> dict:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    key = hashlib.md5(devicekey.encode("utf-8")).digest()
    dec = Cipher(algorithms.AES(key), modes.CBC(base64.b64decode(iv_b64))).decryptor()
    padded = dec.update(base64.b64decode(data_b64)) + dec.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    raw = (unpadder.update(padded) + unpadder.finalize()).rstrip(b"\x02")
    return json.loads(raw.decode("utf-8", errors="replace") or "{}")


class Adapter(BaseAdapter):
    name = "ewelink"
    ports = [8081]               # default; the real port comes from the device's mDNS record
    label = "Sonoff / eWeLink (LAN mode)"
    extra = "ewelink"
    import_check = "cryptography"
    needs_login = True
    login_key = "ewelink"
    cloud = {
        "use": "setup",
        "provider": "eWeLink (CoolKit)",
        "official": False,
        "why": "The device key for LAN mode is only available from the eWeLink account.",
        "summary": ("The login downloads the device keys from the eWeLink account once. Switching and status "
                    "afterwards stay inside the home network."),
    }
    maturity = "simulated"   # tests/sims/ewelink.py (from ITEAD/CoolKit docs): plug, 2/4-ch strip, D1 + UIID-36 dimmer, LAN-encrypted and DIY; no real device yet
    api_contract = [
        "cryptography.hazmat.primitives.padding:PKCS7(_)",
        "cryptography.hazmat.primitives.padding:PKCS7.padder()",
        "cryptography.hazmat.primitives.padding:PKCS7.unpadder()",
        "cryptography.hazmat.primitives.padding:PaddingContext.update(_)",
        "cryptography.hazmat.primitives.padding:PaddingContext.finalize()",
        "cryptography.hazmat.primitives.ciphers:Cipher(_, _)",
        "cryptography.hazmat.primitives.ciphers:Cipher.encryptor()",
        "cryptography.hazmat.primitives.ciphers:Cipher.decryptor()",
        "cryptography.hazmat.primitives.ciphers:CipherContext.update(_)",
        "cryptography.hazmat.primitives.ciphers:CipherContext.finalize()",
        "cryptography.hazmat.primitives.ciphers.algorithms:AES(_)",
        "cryptography.hazmat.primitives.ciphers.modes:CBC(_)",
        "zeroconf.asyncio:AsyncZeroconf()",
        "zeroconf.asyncio:AsyncZeroconf.zeroconf",
        "await zeroconf.asyncio:AsyncZeroconf.async_close()",
        "zeroconf.asyncio:AsyncServiceInfo(_, _)",
        "await zeroconf.asyncio:AsyncServiceInfo.async_request(_, _, question_type)",
        "zeroconf:DNSQuestionType.QM",
        "zeroconf:DNSOutgoing(_)",
        "zeroconf:DNSOutgoing.add_question(_)",
        "zeroconf:DNSOutgoing.packets()",
        "zeroconf:DNSQuestion(_, _, _)",
        "zeroconf:DNSIncoming(_)",
        "zeroconf:DNSIncoming.answers()",
        "zeroconf:DNSText.text",
        "zeroconf.const:_TYPE_TXT",
        "zeroconf.const:_CLASS_IN",
        "zeroconf.const:_FLAGS_QR_QUERY",
        "zeroconf.asyncio:AsyncServiceInfo.properties",
    ]

    # ---- identity ----------------------------------------------------------------------
    @property
    def mdns(self) -> dict[str, str]:
        return (self.device.extra.get("mdns") or {}).get(SERVICE) or {}

    @property
    def deviceid(self) -> str | None:
        did = self.mdns.get("id") or self.creds.get("deviceid")
        if did:
            return did
        m = re.search(r"ewelink_([0-9a-f]{10})", (self.device.name + " " + " ".join(self.device.hostnames)).lower())
        return m.group(1) if m else None

    @property
    def port(self) -> int:
        return int(self.mdns.get("_port") or self.creds.get("port") or 8081)

    def device_ports(self) -> list[int]:
        return [self.port]          # announced in the device's mDNS record; 8081 is only the usual default

    def _encrypted(self) -> bool:
        # DIY mode (ITEAD DIY protocol v1.4) has no "encrypt" TXT field at all: absent means plain. Only when no
        # TXT record was ever seen do we assume LAN mode (a plain request to an encrypted device would get 401).
        mdns = self.mdns
        if not mdns:
            return True
        return str(mdns.get("encrypt", "false")).lower() == "true"

    def _adopt_name(self, name: str | None) -> None:
        """The name the user gave the device in the eWeLink app beats 'eWeLink_10014a7dde'."""
        if name and self.device.extra.get("known_name") != name:
            self.device.extra["known_name"] = name
            if not self.device.extra.get("user_name"):
                self.device.name = name
            self.inventory.save()

    def _devicekey(self) -> str | None:
        if self.creds.get("devicekey"):
            self._adopt_name(self.creds.get("cloud_name"))
            return self.creds["devicekey"]
        try:
            login = self.load_login() or {}
        except Exception:
            return None
        entry = (login.get("devices") or {}).get(self.deviceid or "")
        if entry and entry.get("devicekey"):
            self.creds["devicekey"] = entry["devicekey"]
            self.creds["uiid"] = entry.get("uiid")
            self.creds["cloud_name"] = entry.get("name")
            self.inventory.save()
            self._adopt_name(entry.get("name"))
            return entry["devicekey"]
        return None

    def is_logged_in(self) -> bool:
        if not self._encrypted():
            return True
        return self._devicekey() is not None

    # ---- login (terminal or phone form) ----------------------------------------------------
    login_fields = [
        {"name": "username", "label": "eWeLink e-mail or phone (+49...)", "secret": False},
        {"name": "password", "label": "eWeLink password (not stored)", "secret": True},
        {"name": "country", "label": "country code", "secret": False, "default": "+49"},
    ]

    @classmethod
    def login_with(cls, values: dict[str, str]) -> tuple[bool, str]:
        from ..vendor import sonofflan_cloud as cloud
        import httpx
        username, password = values.get("username", "").strip(), values.get("password", "")
        cc = values.get("country", "").strip() or "+49"
        if not username or not password:
            return False, "username and password required"
        if cc not in cloud.REGIONS:
            return False, f"unknown country code {cc}"
        region = cloud.REGIONS[cc][1]
        payload: dict[str, Any] = {"password": password, "countryCode": cc}
        if "@" in username:
            payload["email"] = username
        else:
            payload["phoneNumber"] = username if username.startswith("+") else "+" + username
        body = json.dumps(payload).encode()
        headers = {"Authorization": "Sign " + base64.b64encode(cloud.sign(body)).decode(),
                   "Content-Type": "application/json", "X-CK-Appid": cloud.APP[0]}
        try:
            with httpx.Client(timeout=15) as client:
                resp = client.post(cloud.API[region] + "/v2/user/login", content=body, headers=headers).json()
                if resp.get("error") == 10004:
                    region = resp["data"]["region"]
                    resp = client.post(cloud.API[region] + "/v2/user/login", content=body, headers=headers).json()
                if resp.get("error") != 0:
                    return False, f"login failed: {resp.get('msg')} (error {resp.get('error')})"
                at = resp["data"]["at"]
                things = client.get(cloud.API[region] + "/v2/device/thing", params={"num": 0},
                                    headers={"Authorization": "Bearer " + at, "X-CK-Appid": cloud.APP[0]}).json()
        except httpx.HTTPError as exc:
            return False, f"eWeLink cloud not reachable ({type(exc).__name__})"
        if things.get("error") != 0:
            return False, f"could not list devices: {things.get('msg')}"
        devices: dict[str, dict] = {}
        for item in things["data"].get("thingList", []):
            d = item.get("itemData") or {}
            if not d.get("deviceid"):
                continue
            devices[d["deviceid"]] = {
                "devicekey": d.get("devicekey"), "name": d.get("name"), "uiid": (d.get("extra") or {}).get("uiid"),
                "model": d.get("productModel"), "brand": d.get("brandName"), "online": d.get("online"),
            }
        cls.store_login({"region": region, "at": at, "fetched": int(time.time()), "devices": devices})
        names = ", ".join(f"{d.get('name') or did} ({d.get('model') or d.get('brand') or '?'})" for did, d in devices.items())
        return True, f"stored keys for {len(devices)} device(s): {names}"

    # ---- LAN transport -------------------------------------------------------------------
    async def _post(self, command: str, data: dict) -> Result:
        import httpx
        did = self.deviceid
        if not did:
            return Result(False, "no eWeLink device id known", hint="run 'rce discover' while the device is on")
        payload: dict[str, Any] = {"sequence": str(int(time.time() * 1000)), "deviceid": did, "selfApikey": "123"}
        if self._encrypted():
            key = self._devicekey()
            if not key:
                return Result(False, "device key missing", hint="ask the user to run in their terminal: rce login ewelink")
            payload["data"], payload["iv"] = encrypt_data(data, key)
            payload["encrypt"] = True
        else:
            payload["data"] = data
        try:
            async with http_client(plain=True, timeout=6) as client:
                r = await client.post(f"http://{self.device.ip}:{self.port}/zeroconf/{command}", json=payload,
                                      headers={"Connection": "close"})
        except httpx.HTTPError as exc:
            return Result(False, f"device not reachable ({type(exc).__name__})", hint="is it powered and on the same Wi-Fi?")
        try:
            resp = r.json()
        except Exception:
            return Result(False, f"unexpected reply (HTTP {r.status_code})",
                          hint="This does not answer like a Sonoff/eWeLink device in LAN mode. Check 'rce show' and "
                               "re-run 'rce discover'; the device's port may have changed.")
        err = resp.get("error", -1)
        if err == 0:
            return Result(True, f"{command} ok", {"seq": resp.get("seq")})
        hints = {401: "the device expects a different key; re-run 'rce login ewelink' (keys change when re-paired)",
                 404: "device id mismatch", 422: "the device rejected the parameters", 400: "malformed request"}
        return Result(False, f"device error {err}", hint=hints.get(err))

    async def close(self) -> None:
        zc, self._zc = getattr(self, "_zc", None), None
        if zc is not None:
            try:
                await asyncio.wait_for(zc.async_close(), 5)
            except Exception:
                pass

    async def _txt_direct(self, name: str, port: int = 5353, deadline: float = 2.4) -> dict | None:
        """Ask the device itself for its TXT record: one DNS question sent straight to its mDNS port from
        an ephemeral UDP port, so the answer comes back to exactly this socket.

        Why not the usual multicast lookup: (1) a unicast answer to UDP 5353 reaches only one of the
        programs listening there on this computer, so a second rce process (or any other mDNS software)
        could swallow it; (2) it needs no multicast, which firewalls and Wi-Fi isolation like to block;
        (3) it takes ~40 ms instead of 1-2 s. Measured on a real Sonoff: the device answers such a question
        at most about once per second (mDNS rate limit), hence one retry after a second."""
        try:
            from zeroconf import DNSIncoming, DNSOutgoing, DNSQuestion, DNSText
            from zeroconf.const import _CLASS_IN, _FLAGS_QR_QUERY, _TYPE_TXT
        except ImportError:
            return None
        out = DNSOutgoing(_FLAGS_QR_QUERY)
        out.add_question(DNSQuestion(name, _TYPE_TXT, _CLASS_IN))
        packet = out.packets()[0]
        loop = asyncio.get_running_loop()
        found: asyncio.Future = loop.create_future()

        class Proto(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                try:
                    records = [r for r in DNSIncoming(data).answers() if isinstance(r, DNSText)]
                except Exception:
                    return
                if records and not found.done():
                    found.set_result(records[0].text)

        try:
            transport, _ = await loop.create_datagram_endpoint(Proto, local_addr=("0.0.0.0", 0))
        except OSError:
            return None
        try:
            end = loop.time() + deadline
            for wait in (1.1, deadline):
                transport.sendto(packet, (self.device.ip, port))
                try:
                    raw = await asyncio.wait_for(asyncio.shield(found), max(0.05, min(wait, end - loop.time())))
                    break
                except asyncio.TimeoutError:
                    if loop.time() >= end:
                        return None
            else:
                return None
        except OSError:
            return None
        finally:
            transport.close()
        props: dict[str, str] = {}
        i = 0
        while i < len(raw):                      # length-prefixed "key=value" strings
            n = raw[i]
            key, _, value = raw[i + 1:i + 1 + n].partition(b"=")
            props[key.decode(errors="replace")] = value.decode(errors="replace")
            i += 1 + n
        return props or None

    def _decode_state(self, props: dict) -> dict | None:
        raw = "".join(props.get(f"data{i}", "") for i in range(1, 5))
        if not raw:
            return {}
        if str(props.get("encrypt", "false")).lower() == "true":
            key = self._devicekey()
            if not key:
                return None
            try:
                return decrypt_data(raw, props.get("iv", ""), key)
            except Exception:
                return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    async def _state(self) -> dict | None:
        """Fresh state from the device's mDNS TXT record (data1..data4, encrypted in LAN mode)."""
        try:
            from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf
        except ImportError:
            return None
        did = self.deviceid
        if not did:
            return None
        if not self.device.ip.startswith("127."):          # a real device: ask it directly first
            props = await self._txt_direct(f"eWeLink_{did}.{SERVICE}")
            if props:
                state = self._decode_state(props)
                if state is not None:
                    return state
        own = True
        aiozc = getattr(self, "_zc", None) if self.persistent else None
        if aiozc is not None:
            own = False
        else:
            try:
                aiozc = AsyncZeroconf()            # ~1.5 s: binds every interface. Kept open by the server.
            except Exception:                      # no usable network interface / multicast blocked
                return None
            if self.persistent:
                self._zc, own = aiozc, False
        try:
            name = f"eWeLink_{did}.{SERVICE}"
            info = AsyncServiceInfo(SERVICE, name)
            # Ask for a MULTICAST answer (QM). The default first question asks for a unicast reply (QU),
            # and a unicast reply to UDP 5353 reaches only ONE process on this computer: with the phone
            # remote server (or any other mDNS program) running, a second process would never see it.
            from zeroconf import DNSQuestionType
            await asyncio.wait_for(
                info.async_request(aiozc.zeroconf, 3000, question_type=DNSQuestionType.QM), 6)
            props = {k.decode() if isinstance(k, bytes) else k: (v.decode() if isinstance(v, bytes) else v)
                     for k, v in (info.properties or {}).items()}
        except Exception:
            return None
        finally:
            if own:
                try:
                    await asyncio.wait_for(aiozc.async_close(), 5)
                except Exception:
                    pass
        if not props:
            return None
        raw = "".join(props.get(f"data{i}", "") for i in range(1, 5))
        if not raw:
            return {}
        if props.get("encrypt", "false").lower() == "true":
            key = self._devicekey()
            if not key:
                return None
            try:
                return decrypt_data(raw, props.get("iv", ""), key)
            except Exception:
                return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    # ---- capabilities ---------------------------------------------------------------------
    def capabilities(self) -> list[Action]:
        ch = Arg("channel", "outlet number, 0-based (multi-channel devices); default all", required=False)
        return [
            Action("status", "Switch state, channels, sensor readings"),
            Action("on", "Switch on", [ch]), Action("off", "Switch off", [ch]), Action("toggle", "Toggle", [ch]),
            Action("channels", "List channels and their state"),
            Action("brightness", "Set brightness 1-100 (dimmers)", [Arg("level")]),
            Action("startup", "Power-on behaviour", [Arg("mode", "on, off or stay", choices=["on", "off", "stay"]), ch]),
            Action("pulse", "Inching: auto-off after N ms (0 disables)", [Arg("ms"), ch]),
        ]

    async def status(self) -> Result:
        state = await self._state()
        if state is None:
            return Result(False, "no state (device silent or key missing)",
                          hint="the device must be on the same Wi-Fi; keys come from 'rce login ewelink'")
        summary = dict(state)
        if "switches" in state:
            summary["channels"] = {s.get("outlet"): s.get("switch") for s in state["switches"]}
        return Result(True, "ok", summary)

    async def do(self, action: str, args: list[str]) -> Result:
        try:
            return await asyncio.wait_for(self._do(action, args), 30)
        except Exception as exc:
            return Result(False, f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
                          hint="check the arguments (see 'rce show <device>') and that the device is on and on this Wi-Fi")

    async def _do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if action == "channels":
            state = await self._state() or {}
            if "switches" in state:
                return Result(True, "ok", {"channels": {s.get("outlet"): s.get("switch") for s in state["switches"]}})
            return Result(True, "single channel", {"channels": {0: state.get("switch")}})
        if self.action(action) is None:
            return self.unknown_action(action)

        if action in ("on", "off", "toggle"):
            channel = int(args[0]) if args and args[0].isdigit() else None
            state = await self._state() or {}
            multi = "switches" in state or (self.mdns.get("type") in ("strip", "4ch") and "switch" not in state)
            if action == "toggle":
                if multi and channel is not None:
                    current = next((s.get("switch") for s in state.get("switches", []) if s.get("outlet") == channel), "off")
                else:
                    current = state.get("switch", "off")
                target = "off" if current == "on" else "on"
            else:
                target = action
            if multi:
                outlets = [channel] if channel is not None else \
                    [s.get("outlet", i) for i, s in enumerate(state.get("switches", []))] or [0, 1, 2, 3]
                res = await self._post("switches", {"switches": [{"switch": target, "outlet": o} for o in outlets]})
            else:
                res = await self._post("switch", {"switch": target})
            if res.ok:
                # error 0 is the device's acknowledgement; report the state we just set instead of asking
                # again over mDNS (the device re-announces within a second, a fresh query costs up to 2.5 s)
                res.message = f"switched {target}" + (f" (channel {channel})" if channel is not None else "")
                if multi:
                    channels = {s.get("outlet"): s.get("switch") for s in state.get("switches", [])}
                    channels.update({o: target for o in outlets})
                    res.data["channels"] = channels
                    if len(channels) == 1:
                        res.data["switch"] = target
                else:
                    res.data["switch"] = target
            return res
        if action == "brightness":
            if not args:
                return Result(False, "level 1-100 required")
            level = max(1, min(100, int(float(args[0]))))
            if str(self.creds.get("uiid")) == "36":      # KING-M4 style dimmer: "bright", 10..100 (SonoffLAN light.py)
                return await self._post("dimmable", {"switch": "on", "bright": max(10, level)})
            return await self._post("dimmable", {"switch": "on", "brightness": level, "mode": 0})   # D1, UIID 44
        if action == "startup":
            if not args:
                return Result(False, "mode required: on, off or stay")
            mode = args[0]
            if len(args) > 1 and args[1].isdigit():
                return await self._post("startups", {"configure": [{"outlet": int(args[1]), "startup": mode}]})
            return await self._post("startup", {"startup": mode})
        if action == "pulse":
            if not args:
                return Result(False, "milliseconds required (0 disables)")
            ms = int(args[0])
            width = min(36000000, max(500, round(ms / 500) * 500))        # device: multiples of 500, 500..36000000
            data = {"pulse": "on" if ms > 0 else "off", "pulseWidth": width if ms > 0 else 500}
            if len(args) > 1 and args[1].isdigit():
                return await self._post("pulses", {"pulses": [{"pulse": data["pulse"], "width": data["pulseWidth"], "outlet": int(args[1])}]})
            return await self._post("pulse", data)
        return self.unknown_action(action)
