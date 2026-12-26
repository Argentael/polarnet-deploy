from deployment.modules import panel
import copy
import unittest
from base64 import urlsafe_b64decode
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from deployment.modules import pair


def inbound(tag, network, port):
    return dict(tag=tag, port=port, protocol="vless", settings=dict(clients=[]),
                streamSettings=dict(network=network, security="reality",
                                    realitySettings=dict(privateKey="old", shortIds=["old"],
                                                         target="example.com:443", serverNames=["example.com"]),
                                    xhttpSettings=dict(path="/test")))


class Fake:
    def __init__(self):
        link = dict(tag="old", protocol="vless",
                    settings=dict(vnext=[dict(users=[dict(id=str(uuid4()))])]),
                    streamSettings=dict(network="xhttp", security="reality",
                                        realitySettings=dict(publicKey="old"), xhttpSettings={}))
        direct = dict(tag="DIRECT", protocol="freedom")
        ru = dict(inbounds=[inbound("local", "raw", 8443), inbound("proxy", "raw", 443)],
                  outbounds=[direct, link], routing=dict(rules=[
                      dict(inboundTag=["local"], outboundTag="DIRECT"),
                      dict(inboundTag=["proxy"], outboundTag="old")]))
        eu = dict(inbounds=[inbound("exit", "xhttp", 443)], outbounds=[direct], routing=dict(rules=[]))
        self.profiles = [dict(name=n, config=c, inbounds=c["inbounds"]) for n, c in [("RU", ru), ("EU", eu)]]
        self.writes = []
        self.rows = {}

    def request(self, route, payload=None):
        if payload is not None:
            assert route in ("config-profiles", "nodes", "hosts")
            self.writes.append((route, copy.deepcopy(payload)))
            uid = str(uuid4())
            if route == "config-profiles":
                rows = [dict(tag=i["tag"], port=i["port"], uuid=str(uuid4()), profileUuid=uid)
                        for i in payload["config"]["inbounds"]]
                self.rows[f"config-profiles/{uid}/inbounds"] = dict(inbounds=rows)
                self.profiles.append(dict(**payload, inbounds=rows, uuid=uid))
            if route == "nodes":
                self.rows["nodes/" + uid] = dict(isConnected=True)
            return dict(uuid=uid)
        if route == "subscription-templates":
            return dict(templates=[])
        if route == "config-profiles":
            return dict(configProfiles=self.profiles)
        if route in ("hosts", "nodes"):
            return []
        return self.rows[route]


class PairTest(unittest.TestCase):
    def flow(self, api, answer="y"):
        answers = ["ru02.example.org", "", "", "", "1", "2", "", "", "", "", "", "", "n", answer]
        with patch.object(pair, "resolve", side_effect=lambda d: panel.resolve(d)), patch("builtins.input", side_effect=answers + ["n"]), patch.object(
                panel, "resolve", side_effect=lambda d: d[:2]), redirect_stdout(StringIO()):
            pair.provision(api)

    def test_create(self):
        api = Fake()
        orig = copy.deepcopy(api.profiles)
        self.flow(api)
        self.assertEqual(api.profiles[:2], orig)
        self.assertEqual([r for r, _ in api.writes], ["config-profiles"]*2 + ["nodes"]*2 + ["hosts"]*2)
        ru, eu, it, bridge, proxy, local = [p for _, p in api.writes]
        self.assertEqual([ru["name"], eu["name"]], ["RU-ENTRY-02", "EU-EXIT-02"])
        self.assertEqual(local["remark"], "🇷🇺 𝐏𝐨𝐥𝐚𝐫𝐧𝐞𝐭 | 𝐌𝐨𝐬𝐜𝐨𝐰 · 𝐑𝐔 𝐎𝐧𝐥𝐲")
        self.assertEqual([i["tag"] for i in ru["config"]["inbounds"]], ["LOCAL-02", "TRANSIT-02"])
        self.assertEqual(ru["config"]["routing"]["rules"][1]["inboundTag"], ["TRANSIT-02"])
        self.assertEqual([it["address"], bridge["address"]], ["it02.example.org", "ru02.example.org"])
        self.assertEqual(proxy["address"], bridge["address"])
        self.assertEqual([proxy["port"], local["port"]], [443, 8443])
        self.assertEqual(proxy["nodes"], local["nodes"])
        self.assertEqual(proxy["inbound"]["configProfileInboundUuid"], bridge["configProfile"]["activeInbounds"][1])
        link = ru["config"]["outbounds"][1]
        self.assertEqual(link["settings"]["address"], it["address"])
        self.assertNotIn("vnext", link["settings"])
        self.assertEqual(link["settings"]["id"], orig[0]["config"]["outbounds"][1]["settings"]["vnext"][0]["users"][0]["id"])
        self.assertEqual(link["tag"], ru["config"]["routing"]["rules"][1]["outboundTag"])
        params = [i["streamSettings"]["realitySettings"] for p in (ru, eu) for i in p["config"]["inbounds"]]
        for field in ("shortIds", "privateKey"):
            self.assertEqual(len({str(p[field]) for p in params}), 3)
        dest = link["streamSettings"]["realitySettings"]
        self.assertEqual(dest["shortId"], params[-1]["shortIds"][0])
        key = X25519PrivateKey.from_private_bytes(urlsafe_b64decode(params[-1]["privateKey"]+"="))
        self.assertEqual(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw),
                         urlsafe_b64decode(dest["password"]+"="))
        with patch("builtins.input", side_effect=["ru02.example.org", "", EOFError]), patch.object(
                panel, "resolve", return_value="ru"), self.assertRaises(EOFError):
            pair.provision(api)
        self.assertEqual(len(api.writes), 6)
        self.assertEqual(api.writes[4][1]["remark"], "🇮🇹 𝐏𝐨𝐥𝐚𝐫𝐧𝐞𝐭 | 𝐌𝐢𝐥𝐚𝐧")

    def test_existing_exit(self):
        api = Fake()
        ru, eu, _ = pair.build(*(p["config"] for p in api.profiles),
                               "ru01.example.org", "it01.example.org", "01")
        for p, cfg in zip(api.profiles, (ru, eu)):
            p.update(config=cfg, inbounds=cfg["inbounds"], uuid=str(uuid4()))
        selected = dict(name="IT-Node-01", countryCode="IT", address="192.0.2.1",
                        isConnected=True, configProfile=dict(
                            activeConfigProfileUuid=api.profiles[1]["uuid"],
                            activeInbounds=[dict(tag="EU-IN-01")]))
        original = api.request

        def request(route, payload=None):
            if route == "nodes" and payload is None:
                return [selected]
            return original(route, payload)

        api.request = request
        before = copy.deepcopy(api.profiles)

        def run():
            answers = ["ru02.example.org", "", "1", "it01.example.org", "1", "", "", "", "", "", "n", "y", "n"]
            with patch.object(pair, "resolve", side_effect=lambda d: panel.resolve(d)), patch("builtins.input", side_effect=answers + ["n"]), patch.object(
                    panel, "resolve", side_effect=lambda d: "192.0.2.1" if d.startswith("it") else "192.0.2.2"):
                pair.provision(api, attach=True)

        run()
        self.assertEqual(api.profiles[:2], before)
        self.assertEqual([r for r, _ in api.writes], ["config-profiles", "nodes", "hosts", "hosts"])
        cfg = api.writes[0][1]["config"]
        self.assertEqual(cfg["outbounds"][1]["settings"], ru["outbounds"][1]["settings"])
        self.assertEqual(cfg["outbounds"][1]["streamSettings"], ru["outbounds"][1]["streamSettings"])
        self.assertNotEqual(cfg["inbounds"][0]["streamSettings"], ru["inbounds"][0]["streamSettings"])
        self.assertEqual(api.writes[1][1]["address"], "ru02.example.org")
        api.profiles = api.profiles[:2]
        ru["outbounds"][1]["streamSettings"]["realitySettings"]["shortId"] = "bad"
        with self.assertRaisesRegex(pair.Problem, "shortId"):
            pair.build(ru, eu, "ru02.example.org", "it01.example.org", "02", "192.0.2.1")
        self.assertEqual(len(api.writes), 4)

    def test_reuse(self):
        api = Fake()
        orig = api.request
        old = dict(uuid=str(uuid4()), name="RU02", countryCode="RU", address="192.0.2.2",
                   port=2222, configProfile=dict(activeInbounds=[], activeConfigProfileUuid=None))
        updates = []

        def request(route, payload=None, patch=False):
            if patch:
                self.assertEqual(route, "nodes")
                updates.append(payload)
                return old
            if route == "nodes" and payload is None:
                return [old]
            if route == "nodes/" + old["uuid"]:
                return dict(old, isConnected=bool(updates))
            return orig(route, payload)

        api.request = request
        answers = ["ru02.example.org", "typo", "y", "x", "02", "IT", "", "01", "02",
                   "bad", "2222", "", "", "", "", "n", "y"]
        with patch.object(pair, "resolve", side_effect=lambda d: panel.resolve(d)), patch(
                "builtins.input", side_effect=answers), patch.object(panel, "resolve",
                side_effect=lambda d: "192.0.2.2" if d.startswith("ru") else "192.0.2.3"):
            pair.provision(api)
        self.assertEqual(len(updates), 1)
        self.assertEqual(set(updates[0]), {"uuid", "address", "configProfile"})
        self.assertEqual(updates[0]["uuid"], old["uuid"])
        self.assertEqual(api.writes[-1][1]["nodes"], [old["uuid"]])
        self.assertEqual(len(api.writes), 5)

    def test_reuse_declined(self):
        api = Fake()
        orig = api.request
        old = dict(name="RU02", countryCode="RU", address="ru02.example.org",
                   uuid=str(uuid4()), port=2222)
        api.request = lambda route: [old] if route == "nodes" else orig(route)
        with patch("builtins.input", side_effect=["ru02.example.org", "n"]), patch.object(
                panel, "resolve", return_value="192.0.2.2"), self.assertRaisesRegex(pair.Problem, "Cancelled"):
            pair.provision(api, attach=True)
        self.assertFalse(api.writes)

    def test_shared_city_labels(self):
        api = Fake()
        orig = api.request
        label = "🇮🇹 𝐏𝐨𝐥𝐚𝐫𝐧𝐞𝐭 | 𝐌𝐢𝐥𝐚𝐧"
        def request(route, payload=None):
            if route == "hosts" and not payload:
                return [dict(remark=label, address="ru01.example.org")]
            return orig(route, payload)
        api.request = request
        self.flow(api)
        self.assertEqual(api.writes[4][1]["remark"], label)

    def test_free_number(self):
        api = Fake()
        api.profiles.extend(dict(name=name, inbounds=[]) for name in ("RU-ENTRY-01", "RU Bridge 02"))
        self.flow(api)
        self.assertEqual(api.writes[0][1]["name"], "RU-ENTRY-03")

    def test_cancel(self):
        api = Fake()
        with self.assertRaises(pair.Problem):
            self.flow(api, "n")
        self.assertFalse(api.writes)

    def test_bad_route(self):
        api = Fake()
        api.profiles[0]["config"]["routing"]["rules"][1]["outboundTag"] = "missing"
        with self.assertRaises(pair.Problem):
            self.flow(api)
        self.assertFalse(api.writes)


    def test_ports(self):
        for ports, exit_port in [([443, 2222], 443), ([80, 8443], 443), ([443, 8443], 2222)]:
            with self.assertRaises(pair.Problem):
                pair.validate_ports([dict(port=2222)]*2, list(enumerate(ports)), exit_port)
        with patch("builtins.input", side_effect=["443,8444", "q"]), self.assertRaises(pair.Problem):
            pair.confirm_firewall([dict(port=2222)], [("t",443), ("l",8443)], 443)

    def test_ufw(self):
        dns = {"ru.example.org": "192.0.2.1", "eu.example.org": "192.0.2.2"}
        status = """Status: active
2222/tcp ALLOW IN 192.0.2.3 # POLARNET Panel API
443/tcp ALLOW IN Anywhere # POLARNET RU Bridge
8443/tcp ALLOW IN Anywhere # POLARNET RU Local
443/tcp (v6) ALLOW IN Anywhere (v6) # POLARNET RU Bridge
"""
        with patch.object(pair.shutil, "which", return_value=True), patch.object(pair.os, "geteuid", return_value=0), patch.object(
                panel, "local_addresses", return_value={"192.0.2.1"}), patch.object(
                pair.subprocess, "check_output", return_value=status), patch("builtins.input", return_value="443"):
            pair.confirm_firewall([dict(port=2222)], [("t",443), ("l",8443)], 443, dns)
            with self.assertRaises(pair.Problem):
                pair.confirm_firewall([dict(port=2222)], [("t",443), ("l",8444)], 443, dns)

    def test_unconfirmed_writes(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        for fail_at in range(1, 9):
            with self.subTest(fail_at=fail_at), TemporaryDirectory() as tmp:
                api = Fake()
                api.host, api.port = "example.org", 443
                original = api.request
                records = {"hosts": [], "nodes": [], "internal-squads": [], "users": []}
                template_id = str(uuid4())

                def request(route, payload=None):
                    if route == "subscription-templates":
                        return dict(templates=[dict(templateType="STASH"), dict(
                            templateType="XRAY_JSON", uuid=template_id, name="Russia")])
                    if route.startswith("users/by-username/"):
                        return next(iter(records["users"]), None)
                    if route == "internal-squads" and payload is None:
                        return dict(internalSquads=records[route])
                    if payload is None and route in records:
                        return records[route]
                    if route in ("internal-squads", "users"):
                        result = dict(id=73) if route == "users" else dict(uuid=str(uuid4()))
                        api.writes.append((route, copy.deepcopy(payload)))
                    else:
                        result = original(route, payload)
                    if payload is not None:
                        if route in records:
                            row = copy.deepcopy(payload)
                            if route == "nodes":
                                cfg = row["configProfile"]
                                cfg["activeInbounds"] = [dict(uuid=u) for u in cfg["activeInbounds"]]
                            if route == "users":
                                row["status"] = "ACTIVE"
                                row["activeInternalSquads"] = [dict(uuid=u) for u in row["activeInternalSquads"]]
                            if route == "internal-squads":
                                row["inbounds"] = [dict(uuid=u) for u in row["inbounds"]]
                            records[route].append(dict(row, **result))
                        if len(api.writes) == fail_at:
                            raise TimeoutError
                    return result

                api.request = request
                path = Path(tmp) / "pending.json"
                answers = ["ru02.example.org", "", "", "", "1", "2", "", "", "", "", "", "", "0", "", "y", "365", "y"]
                with patch.object(pair, "resolve", side_effect=lambda d: d[:2]), patch.object(
                        panel, "resolve", side_effect=lambda d: d[:2]), redirect_stdout(StringIO()):
                    with pair.Journal(path) as journal, self.assertRaises(TimeoutError), patch(
                            "builtins.input", side_effect=answers + ["443,8443", "443"]):
                        pair.provision(api, journal=journal)
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                    with pair.Journal(path) as journal, patch(
                            "builtins.input", side_effect=["y", "443,8443", "443"]):
                        pair.provision(api, journal=journal)
                self.assertEqual(len(api.writes), 8)
                self.assertFalse(path.exists())
                self.assertNotIn("xrayJsonTemplateUuid", records["hosts"][0])
                self.assertEqual(records["hosts"][1]["xrayJsonTemplateUuid"], template_id)
                self.assertTrue(all("fingerprint" not in host for host in records["hosts"]))
                user, = records["users"]
                squad, = records["internal-squads"]
                self.assertEqual(squad["inbounds"], records["nodes"][0]["configProfile"]["activeInbounds"])
                self.assertEqual(user["activeInternalSquads"], [dict(uuid=squad["uuid"])])
                link = api.writes[0][1]["config"]["outbounds"][1]
                self.assertEqual(link["settings"]["id"], user["vlessUuid"])
                self.assertEqual(user["username"], "bridge-ru-02")

    def test_attach_recover_and_edit_before_hosts(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        api = Fake()
        api.host, api.port = "example.org", 443
        ru, eu, _ = pair.build(*(p["config"] for p in api.profiles),
                               "ru01.example.org", "it01.example.org", "01")
        for p, cfg in zip(api.profiles, (ru, eu)):
            p.update(config=cfg, inbounds=cfg["inbounds"], uuid=str(uuid4()))
        pid, node, template = api.profiles[1]["uuid"], str(uuid4()), str(uuid4())
        row = dict(uuid=str(uuid4()), profileUuid=pid, tag="EU-IN-01")
        selected = dict(uuid=node, name="IT-01", countryCode="IT", address="it01.example.org",
                        isConnected=True, configProfile=dict(activeConfigProfileUuid=pid, activeInbounds=[row]))
        api.rows["nodes/" + node] = selected
        api.rows[f"config-profiles/{pid}/inbounds"] = dict(inbounds=[row])
        original = api.request
        records = {}
        def request(route, payload=None):
            if route == "nodes" and payload is None:
                return [selected]
            if route == "subscription-templates":
                return dict(templates=[dict(templateType="XRAY_JSON", uuid=template, name="Russia")])
            if route.startswith("users/by-username/"):
                return records.get("users")
            if route == "internal-squads" and payload is None:
                return dict(internalSquads=[records[route]] if route in records else [])
            if route in ("internal-squads", "users"):
                api.writes.append((route, payload))
                if route == "users":
                    records[route] = dict(payload, id=73, status="ACTIVE", activeInternalSquads=[
                        dict(uuid=u, name="SVC-RU-02") for u in payload["activeInternalSquads"]])
                else:
                    records[route] = dict(payload, uuid=str(uuid4()))
                return records[route]
            if route == "config-profiles" and payload:
                original(route, payload)
                raise TimeoutError
            if route.endswith("/inbounds") and route != f"config-profiles/{pid}/inbounds":
                return {}
            return original(route, payload)
        api.request = request
        answers = ["ru03.example.org", "02", "1", "", "1", "", "", "", "", "", "1", "0",
                   "y", "365", "b", "360", "y", "443,8443", "443"]
        with TemporaryDirectory() as tmp, patch.object(pair, "local_rules", return_value={}), patch.object(
                pair, "resolve", side_effect=lambda d: d[:2]), patch.object(
                panel, "resolve", side_effect=lambda d: d[:2]), redirect_stdout(StringIO()):
            path = Path(tmp) / "pending.json"
            with pair.Journal(path) as journal, self.assertRaises(TimeoutError), patch(
                    "builtins.input", side_effect=answers):
                pair.provision(api, True, journal)
            with pair.Journal(path) as journal, patch("builtins.input", side_effect=[
                    "e", "0", "1", "y", "443,8443", "443"]):
                pair.provision(api, True, journal)
            self.assertFalse(path.exists())
        self.assertEqual([k for k, v in api.writes],
                         ["config-profiles", "internal-squads", "users", "nodes", "hosts", "hosts"])
        self.assertNotIn("xrayJsonTemplateUuid", api.writes[-2][1])
        self.assertEqual(api.writes[-1][1]["xrayJsonTemplateUuid"], template)
        self.assertEqual(records["internal-squads"]["inbounds"], [row["uuid"]])

    def test_resume_079_pending_numeric_user(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import Mock
        body = dict(username="bridge-ru-03", vlessUuid=str(uuid4()), trafficLimitBytes=0,
                    expireAt="2030-01-01T00:00:00.000Z", activeInternalSquads=[str(uuid4())])
        row = dict(body, id=42, status="ACTIVE", activeInternalSquads=[
            dict(uuid=body["activeInternalSquads"][0], name="SVC-RU-03")])
        key = "users/bridge-ru-03"
        api = Mock()
        api.request.return_value = row
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            with pair.Journal(path) as journal:
                journal.data = dict(done={}, pending=key)
                journal.save()
            with pair.Journal(path) as journal:
                self.assertEqual(journal.write(api, "users", body), 42)
                api.request.assert_called_once_with("users/by-username/bridge-ru-03")
            with pair.Journal(path) as journal:
                self.assertNotIn("pending", journal.data)
                self.assertEqual(journal.data["done"][key], 42)
                row["id"] = 43
                with self.assertRaises(pair.Problem):
                    journal.write(api, "users", body)
                row.update(id=42, vlessUuid=str(uuid4()))
                with self.assertRaises(pair.Problem):
                    journal.write(api, "users", body)
        self.assertTrue(all(len(call.args) == 1 for call in api.request.call_args_list))

    def test_existing_exit_service(self):
        node, profile, inbound_id = [str(uuid4()) for _ in range(3)]
        row = dict(uuid=inbound_id, profileUuid=profile, tag="EU-IN-01")
        api = Fake()
        api.rows["nodes/" + node] = dict(isConnected=True, configProfile=dict(
            activeConfigProfileUuid=profile, activeInbounds=[row]))
        api.rows["config-profiles/" + profile + "/inbounds"] = dict(inbounds=[row])
        ref = [profile, row["tag"], node]
        self.assertEqual(pair.exit_inbound_id(api, ref), inbound_id)
        api.rows["nodes/" + node]["isConnected"] = False
        with self.assertRaises(pair.Problem):
            pair.exit_inbound_id(api, ref)

    def test_service_collision(self):
        api = Fake()
        api.rows["internal-squads"] = dict(internalSquads=[dict(name="SVC-RU-02")])
        with patch("builtins.input", return_value="y"), self.assertRaises(pair.Problem):
            pair.service_plan(api, "02", {}, None)
        self.assertFalse(api.writes)

    def test_template_override(self):
        api = Fake()
        templates = [dict(name=n, uuid=str(uuid4()), templateType="XRAY_JSON") for n in ("A","Russia")]
        hosts = [dict(remark=n) for n in ("Milan", "Moscow")]
        with patch.object(api, "request", return_value=dict(templates=templates)), patch(
                "builtins.input", side_effect=["9", "01", "0"]):
            pair.choose_templates(api, hosts)
        self.assertEqual(hosts[0]["xrayJsonTemplateUuid"], templates[0]["uuid"])
        self.assertNotIn("xrayJsonTemplateUuid", hosts[1])


if __name__ == "__main__":
    unittest.main()
