"""Provision a bridge with a new or existing exit."""
import copy
import subprocess
import shutil
import os
from pathlib import Path

if __package__:
    from .recovery import Journal, same_object, object_id
else:
    from recovery import Journal, same_object, object_id
import re
import secrets
import sys
import time
from base64 import urlsafe_b64encode
from uuid import UUID, uuid4
from datetime import datetime, timedelta, timezone

if __package__:
    from .panel import Problem, domain_input, field, number, require, resolve, safe, select, yes, wizard, ask, remember
else:
    from panel import Problem, domain_input, field, number, require, resolve, safe, select, yes, wizard, ask, remember


def keys():
    try:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
    except ImportError:
        raise Problem("Install python3-cryptography on this machine first") from None
    key = X25519PrivateKey.generate()
    private = key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return tuple(urlsafe_b64encode(k).decode().rstrip("=") for k in (private, public))


def rotate(inbound, network, tag):
    stream = inbound["streamSettings"]
    require(inbound["protocol"] == "vless" and stream["network"] == network
            and stream["security"] == "reality" and not inbound["settings"].get("clients"),
            "Expected VLESS REALITY with empty clients and " + network)
    inbound["tag"] = tag
    reality = stream["realitySettings"]
    require(not any(k in reality for k in ("mldsa65Seed", "mldsa65Verify", "dest")),
            "Unsupported REALITY template")
    private, public = keys()
    sid = secrets.token_hex(8)
    reality.update(privateKey=private, shortIds=[sid])
    return reality, public, sid


def choose_exit(api, templates):
    candidates = []
    profiles = {p["uuid"]: p for p in templates}
    for node in api.request("nodes"):
        active = node.get("configProfile") or {}
        profile = profiles.get(active.get("activeConfigProfileUuid"))
        if not profile or node.get("countryCode") == "RU" or not node["isConnected"] or node.get("isDisabled"):
            continue
        incoming = profile["config"].get("inbounds", [])
        if len(incoming) != 1:
            continue
        inbound = incoming[0]
        stream = inbound.get("streamSettings", {})
        if (inbound.get("protocol") == "vless" and stream.get("network") == "xhttp"
                and stream.get("security") == "reality" and any(
                    row["tag"] == inbound["tag"] for row in active["activeInbounds"])):
            candidates.append((node, profile))
    return select(candidates, "existing EU Exit", lambda pair:
                  f"{pair[0]['name']} / {pair[0]['address']} / {pair[1]['name']}")[0]


def check_link(server, stream, eu, ip, inbound):
    require(server["address"].lower() in (eu, ip) and server["port"] == inbound["port"],
            "Choose a working RU template already using this exit address and port")
    dest = inbound["streamSettings"]
    reality = dest["realitySettings"]
    client = stream["realitySettings"]
    require(client.get("serverName") in reality["serverNames"]
            and client.get("shortId", "") in reality["shortIds"]
            and stream["xhttpSettings"]["path"] == dest["xhttpSettings"]["path"],
            "Exit SNI, shortId or XHTTP path mismatch. Check the RU template.")
    try:
        import cryptography
    except ImportError:
        raise Problem("Install python3-cryptography on this machine first") from None
    from base64 import urlsafe_b64decode
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    key = X25519PrivateKey.from_private_bytes(urlsafe_b64decode(reality["privateKey"] + "=="))
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    require(client.get("password", client.get("publicKey")) == urlsafe_b64encode(public).decode().rstrip("="),
            "RU template uses a different exit key")


def build(bridge, exit_config, ru, eu, num, existing_ip=None):
    bridge, exit_config = copy.deepcopy((bridge, exit_config))
    transit, local, out = "TRANSIT-" + num, "LOCAL-" + num, "EXIT"
    require(len(exit_config["inbounds"]) == 1 and len(bridge["inbounds"]) == 2,
            "Expected two RU inbounds and one exit inbound")
    inbound = exit_config["inbounds"][0]
    if not existing_ip:
        old = inbound["tag"]
        reality, public, sid = rotate(inbound, "xhttp", "EU-IN-" + num)
        for rule in exit_config["routing"]["rules"]:
            if "inboundTag" in rule:
                require(rule["inboundTag"] == [old], "Unexpected exit route")
                rule["inboundTag"] = [inbound["tag"]]
        require(reality["serverNames"] and reality["target"], "Missing exit SNI or target")
    require(all(v["protocol"] in ("freedom", "blackhole") for v in exit_config["outbounds"]),
            "Unexpected exit outbound")
    links = [v for v in bridge["outbounds"] if v["protocol"] == "vless"]
    require(len(links) == 1, "Expected one VLESS bridge outbound")
    link = links[0]
    require(not any(v is not link and v["tag"] == out for v in bridge["outbounds"]),
            "EXIT is already used by another outbound")
    old_link = link["tag"]
    link["tag"] = out
    settings = link["settings"]
    if "vnext" in settings:
        require(len(settings["vnext"]) == 1, "Expected a single exit")
        server = settings["vnext"][0]
        require(len(server["users"]) == 1, "Expected one service UUID")
        user = server["users"][0]
        require(set(settings) == {"vnext"} and set(server) <= {"address", "port", "users"}
                and not ({"address", "port", "users", "vnext"} & user.keys()),
                "Unsupported nested VLESS settings; check template")
        server = link["settings"] = {**user, **{k: v for k, v in server.items() if k != "users"}}
    else:
        user = server = settings
    UUID(user["id"])
    stream = link["streamSettings"]
    require(stream["network"] == "xhttp" and stream["security"] == "reality",
            "Expected XHTTP REALITY outbound")
    if not existing_ip:
        source = inbound["streamSettings"]["xhttpSettings"]
        stream["xhttpSettings"]["path"] = source["path"]
        target = stream["realitySettings"]
        target.pop("publicKey", None)
        target.update(password=public, shortId=sid, serverName=reality["serverNames"][0])
    else:
        check_link(server, stream, eu, existing_ip, inbound)
    reality_client = stream["realitySettings"]
    if "publicKey" in reality_client:
        reality_client.setdefault("password", reality_client.pop("publicKey"))
    server.update(address=eu, port=inbound["port"])
    ports = {}
    rules = bridge["routing"]["rules"]
    for entry in bridge["inbounds"]:
        matches = [r for r in rules if entry["tag"] in r.get("inboundTag", [])]
        require(len(matches) == 1 and matches[0]["inboundTag"] == [entry["tag"]],
                "Expected one explicit routing rule per RU inbound")
        rule = matches[0]
        dest = rule["outboundTag"]
        require(dest in (old_link, "DIRECT"), "Unexpected bridge route")
        tag = transit if dest == old_link else local
        rule.update(inboundTag=[tag], outboundTag=out if tag == transit else "DIRECT")
        reality, _, _ = rotate(entry, "raw", tag)
        reality.update(target="127.0.0.1:9443", serverNames=[ru], xver=0)
        ports[tag] = entry["port"]
    for rule in rules:
        if rule.get("outboundTag") == old_link:
            rule["outboundTag"] = out
    require(len(set(ports.values())) == 2 and any(
        v["tag"] == "DIRECT" and v["protocol"] == "freedom" for v in bridge["outbounds"]),
        "Check LOCAL and TRANSIT routes and ports")
    return bridge, exit_config, [(transit, ports[transit]), (local, ports[local])]


def check_free(api, nodes, profiles, ips, reuse):
    current = api.request("config-profiles")["configProfiles"]
    names = {p["name"].casefold() for p in profiles}
    tags = {i["tag"] for p in profiles for i in p["config"]["inbounds"]}
    for p in current:
        require(p["name"].casefold() not in names and
                not tags.intersection(i["tag"] for i in p["inbounds"]),
                "Profile name or inbound tag already exists")
    endpoints = set(ips) | {n["address"] for n in nodes}
    registered = api.request("nodes")
    if reuse:
        require(any(snapshot(n) == snapshot(reuse) and not n.get("isDisabled")
                    for n in registered if n["uuid"] == reuse["uuid"]), "RU node changed. Check Nodes.")
    for existing in registered:
        if reuse and existing["uuid"] == reuse["uuid"]:
            continue
        require(existing["address"].lower() not in endpoints and all(
            existing["name"].casefold() != n["name"].casefold() for n in nodes),
            "Node name or address already registered")
    for existing in api.request("hosts"):
        require(not reuse or reuse["uuid"] not in (existing.get("nodes") or []), "RU node has linked Hosts")
        require(existing["address"].lower() not in endpoints, "Host address already registered")



def snapshot(node):
    cfg = node.get("configProfile") or {}
    return (node["uuid"], node["name"], node["address"], node["port"], node["countryCode"],
            cfg.get("activeConfigProfileUuid"), sorted(i["uuid"] for i in cfg.get("activeInbounds", [])))


def host_fields(code, endpoints, ru):
    used = set()
    hosts = []
    for country, (_, port) in zip((code, "RU"), endpoints):
        city = field(country + " city (English)", {"RU": "Moscow", "IT": "Milan"}.get(country, ""),
                     str, lambda c: re.fullmatch(r"[A-Za-z][A-Za-z .'-]{0,49}", c),
                     "Use English letters, e.g. Milan")
        flag = "".join(chr(0x1F1E6 + ord(c) - 65) for c in country)
        bold = "".join(chr(0x1D400 + ord(c)-65) if c.isupper() else
                       chr(0x1D41A + ord(c)-97) if c.islower() else c for c in city)
        label = f"{flag} 𝐏𝐨𝐥𝐚𝐫𝐧𝐞𝐭 | {bold}"
        if country == "RU":
            label += " · 𝐑𝐔 𝐎𝐧𝐥𝐲"
        remark = field(country + " host label", label, str,
                       lambda v: v.isprintable() and 1 <= len(v) <= 100 and v.casefold() not in used,
                       "Label already used or invalid. Enter a unique label up to 100 characters.")
        used.add(remark.casefold())
        hosts.append(dict(remark=remark, address=ru, sni=ru, port=port))
    return hosts


def choose_templates(api, hosts):
    items = [t for t in api.request("subscription-templates")["templates"]
             if t["templateType"] == "XRAY_JSON"]
    print("  CLIENT / Xray JSON templates")
    print("  [00] Panel default (no override)")
    for i, t in enumerate(items, 1):
        print(f"  [{i:02}] {safe(t['name'])}")
    for host, role in zip(hosts, ("TRANSIT", "LOCAL")):
        matches = [i for i, t in enumerate(items, 1) if t["name"].casefold() == "russia"]
        default = matches[0] if role == "LOCAL" and len(matches) == 1 else 0
        selection = tuple(t["uuid"] for t in items)
        label = f"{role} / {safe(host['remark'])} template"
        n = field(label, str(default), int, lambda v: 0 <= v <= len(items),
                  f"Choose 0..{len(items)}", choices=selection) if items else 0
        host.pop("xrayJsonTemplateUuid", None)
        if n:
            host["xrayJsonTemplateUuid"] = str(UUID(items[n-1]["uuid"]))
    return {t["uuid"]: safe(t["name"]) for t in items}


def service_plan(api, num, bridge, existing):
    username = "bridge-ru-" + num
    squad = "SVC-RU-" + num
    print(f"  Optional: create {username} and a NEW squad {squad} for the exit inbound only.")
    print("  No keeps the service UUID from the RU template. Existing squads stay unchanged.")
    if not yes("Create this service user and dedicated squad?"):
        return None
    require(not any(row["name"].casefold() == squad.casefold()
                    for row in api.request("internal-squads")["internalSquads"]),
            "Service squad already exists. Check Panel or choose another number.")
    require(api.request("users/by-username/" + username) is None,
            "Service username already exists. Check Panel or choose another number.")
    days = number("Service account lifetime in days", "365", 1, 3650)
    expiry = datetime.now(timezone.utc) + timedelta(days=days)
    user = dict(username=username, vlessUuid=str(uuid4()), trafficLimitBytes=0,
                expireAt=expiry.strftime("%Y-%m-%dT%H:%M:%S.000Z"))
    link = next(o for o in bridge["outbounds"] if o["protocol"] == "vless")
    link["settings"]["id"] = user["vlessUuid"]
    return dict(user=user, squad=squad, existing=existing)


def review_service(service):
    if service:
        print("  NEW service user", service["user"]["username"], "/ unlimited traffic / expires",
              service["user"]["expireAt"], "/ new exit-only squad", service["squad"])
    else:
        print("  Reusing service UUID from RU template. Assign exit access manually.")


def exit_inbound_id(api, reference):
    pid, tag, node_id = reference
    node = api.request("nodes/" + node_id)
    active = node["configProfile"]
    require(node["isConnected"] and not node.get("isDisabled") and active["activeConfigProfileUuid"] == pid,
            "Existing exit changed or offline")
    rows = api.request(f"config-profiles/{pid}/inbounds")["inbounds"]
    require(len(rows) == 1 and rows[0]["profileUuid"] == pid and rows[0]["tag"] == tag
            and any(i["uuid"] == rows[0]["uuid"] for i in active["activeInbounds"]),
            "Check the selected EU inbound")
    return str(UUID(rows[0]["uuid"]))


def prepare(api, attach):
    ru, ip = domain_input("Bridge domain (ru02.example.com)")
    ips = [ip]
    registered = api.request("nodes")
    existing_hosts = api.request("hosts")
    matches = [n for n in registered if n["address"].lower() in (ru, ip)]
    require(len(matches) <= 1, "Multiple registrations for this bridge. Check Nodes.")
    reuse = matches[0] if matches else None
    if reuse:
        print("  Registered bridge:", safe(reuse["name"]), safe(reuse["address"]), "API", reuse["port"])
        require(reuse["countryCode"] == "RU" and not reuse.get("isDisabled"),
                "Only an enabled RU node can be reused")
    require(not any(h["address"].lower() in (ru, ip) or
                    (reuse and reuse["uuid"] in (h.get("nodes") or [])) for h in existing_hosts),
            "Bridge already has Hosts. Check the existing setup before changing it.")
    if reuse:
        print("  This replaces its active profile and inbounds. Existing connections may drop.")
        if not yes("Reuse this RU node and set its address to " + ru + "?"):
            raise Problem("Cancelled before writing")
    templates = api.request("config-profiles")["configProfiles"]
    match = re.fullmatch(r"ru([0-9]{2,4})(\..+)", ru)
    taken = {p["name"].casefold() for p in templates}
    tags = {i["tag"] for p in templates for i in p["inbounds"]}
    names = {n["name"].casefold() for n in registered if n is not reuse}

    def free(n):
        return (re.fullmatch("[0-9]{2,4}", n) and int(n) and
                not names.intersection({f"ru-{n}", f"ru-node-{n}", f"ru{n}"})
                and not taken.intersection({f"ru bridge {n}", f"ru-entry-{n}"})
                and not tags.intersection({"PROXY-"+n, "TRANSIT-"+n, "LOCAL-"+n})
                and (attach or (not taken.intersection({f"eu exit {n}", f"eu-exit-{n}"}) and "EU-IN-"+n not in tags)))

    preferred = str(int(match[1])).zfill(2) if match else ""
    suggested = preferred if free(preferred) else next(
        (f"{i:02d}" for i in range(1, 10000) if free(f"{i:02d}")), None)
    require(suggested, "No available pair numbers")
    if preferred and preferred != suggested:
        print("  Number", preferred, "is taken. Suggested free number:", suggested)
    num = field("Pair number", suggested,
                lambda s: str(int(s)).zfill(2) if re.fullmatch("[0-9]{1,4}", s) else "", free,
                "Invalid or occupied number. Choose another number from 01 to 9999.")
    if attach:
        selected, exit_tpl = choose_exit(api, templates)
        code = selected["countryCode"]
        address = selected["address"].lower()
        eu, exit_ip = domain_input("Exit domain", "" if re.fullmatch(r"[0-9.]+", address) else address,
                                   lambda d, a: a != ip and address in (d, a))
    else:
        code = field("Exit country code", "IT", str.upper,
                     lambda c: re.fullmatch("[A-Z]{2}", c) and c != "RU", "Use a two-letter exit country code")
        require(f"{code.lower()}-{num}" not in names, "Exit name already registered")
        occupied = {n["address"].lower() for n in registered + existing_hosts}
        eu, exit_ip = domain_input("New exit domain", code.lower() + num + ru[ru.index("."):],
                                   lambda d, a: a != ip and not occupied.intersection((d, a)))
    require(re.fullmatch("[A-Z]{2}", code) and code != "RU", "Invalid exit country")
    while True:
        bridge, = select(templates, "RU Bridge template", lambda p: p["name"])
        if not attach:
            exit_tpl, = select(templates, "EU Exit template", lambda p: p["name"])
        try:
            b, e, endpoints = build(bridge["config"], exit_tpl["config"], ru, eu, num,
                                    existing_ip=exit_ip if attach else None)
            break
        except (Problem, KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
            print("  [!]", str(exc) if isinstance(exc, Problem) else "Incompatible template format")
            if not yes("Choose templates again?"):
                raise Problem("Cancelled before writing") from None
    profiles = [dict(name="RU-ENTRY-" + num, config=b)]
    machines = [("RU", ru)]
    if not attach:
        profiles.append(dict(name="EU-EXIT-" + num, config=e))
        machines.append((code, eu))
        ips.append(exit_ip)
    nodes = []
    for country, address in machines:
        if country == "RU" and reuse:
            nodes.append(dict(name=reuse["name"], address=ru, port=reuse["port"], countryCode="RU"))
        else:
            port = number(country + " API port", "2222", 1, 65535)
            nodes.append(dict(name=f"{country}-{num}", address=address, port=port, countryCode=country))
    hosts = host_fields(code, endpoints, ru)
    labels = choose_templates(api, hosts)
    existing = [exit_tpl["uuid"], e["inbounds"][0]["tag"], selected.get("uuid")] if attach else None
    service = service_plan(api, num, b, existing)
    if service and existing:
        service["inbound"] = exit_inbound_id(api, existing)
    for node, profile, ip in zip(nodes, profiles, ips):
        print(" ", safe(node["name"]), node["address"], ip, "API", node["port"], "/", profile["name"])
        for entry in profile["config"]["inbounds"]:
            print("    ", entry["tag"], "TCP", entry["port"])
    for host in hosts:
        print("  Host", safe(host["remark"]), host["address"], host["port"], "/",
              labels.get(host.get("xrayJsonTemplateUuid"), "Panel default"))
    print("  Recovery temporarily stores generated profiles and keys in a private local file (0600).")
    review_service(service)
    print("  Verify DNS, API access, VPN ports and exit firewall. Existing squads remain unchanged.")
    if attach:
        print("  Existing exit unchanged:", safe(selected["name"]), eu, exit_ip)
        print("  Allow", ips[0], "on exit TCP", e["inbounds"][0]["port"], "before testing.")
    count = len(nodes) * 2 + 2 - int(bool(reuse)) + (2 if service else 0)
    action = f" and reconfigure {safe(reuse['name'])}" if reuse else ""
    validate_ports(nodes, endpoints, e["inbounds"][0]["port"])
    if not yes(f"Create {count} new objects{action}?"):
        raise Problem("Cancelled before writing")
    require(resolve(ru) == ips[0] and resolve(eu) == exit_ip, "DNS changed")
    check_free(api, nodes, profiles, ips, reuse)
    return profiles, nodes, hosts, endpoints, reuse, {ru: ips[0], eu: exit_ip}, e["inbounds"][0]["port"], service


def validate_ports(nodes, endpoints, exit_port):
    ports = [p for _, p in endpoints]
    require(all(type(p) is int and 1 <= p <= 65535 for p in ports + [exit_port]),
            "Invalid template port")
    require(not set(ports + [nodes[0]["port"]]).intersection({80, 9443})
            and nodes[0]["port"] not in ports, "RU ports conflict with API or Caddy")
    require(len(nodes) == 1 or nodes[1]["port"] != exit_port, "EU API and VPN ports conflict")


def local_rules(dns):
    if not shutil.which("ufw") or not shutil.which("ip") or os.geteuid() != 0:
        return {}
    if __package__:
        from .panel import local_addresses
    else:
        from panel import local_addresses
    local = local_addresses()
    domains = [d for d, ip in dns.items() if ip in local]
    if not domains:
        return {}
    text = subprocess.check_output(["ufw", "status"], text=True)
    require(text.startswith("Status: active"), "Local UFW inactive")
    rules = {}
    for port, source, role in re.findall(
            r"^(\d+)/tcp\s+ALLOW(?: IN)?\s+(\S+)\s+# POLARNET (Panel API|RU Bridge|RU Local|EU Exit)\s*$",
            text, re.M):
        rules.setdefault(role, set()).add((int(port), source))
    return {d: rules for d in domains}


def confirm_firewall(nodes, endpoints, exit_port, dns=None):
    validate_ports(nodes, endpoints, exit_port)
    rules = local_rules(dns) if dns else {}
    domains = list(dns) if dns else ["RU", "EU"]
    for idx, (roles, expected) in enumerate([(["RU Bridge", "RU Local"], [p for _, p in endpoints]),
                                               (["EU Exit"], [exit_port])]):
        domain = domains[idx]
        if domain in rules:
            actual = rules[domain]
            if idx < len(nodes):
                require({port for port, _ in actual.get("Panel API", [])} == {nodes[idx]["port"]},
                        "Local Panel API port mismatch")
            for role, port in zip(roles, expected):
                source = dns[domains[0]] if idx else "Anywhere"
                require((port, source) in actual.get(role, set()), f"Check local UFW rule for {role} TCP {port}")
            print("  Local UFW ports verified:", domain)
            continue
        label = ", ".join(roles)
        while True:
            prompt = f"{domain} / {label} TCP ports from ufw status (comma separated, q cancels)"
            raw = ask(prompt)
            require(raw.lower() != "q", "Cancelled before writing")
            if [v.strip() for v in raw.split(",")] == list(map(str, expected)):
                remember(prompt, "", raw)
                break
            print(f"  Expected {expected}. Check the remote firewall or cancel with q.")


def new_plan(api, attach, journal):
    plan = prepare(api, attach)
    if journal:
        confirm_firewall(plan[1], plan[3], plan[6], plan[5])
    return plan


def resume_plan(api, data):
    plan = copy.deepcopy(data["plan"])
    keys = [*data["done"], data.get("pending", "")]
    editable = not any(k.startswith("hosts/") for k in keys)
    labels = {}
    if editable:
        labels = {t["uuid"]: safe(t["name"]) for t in api.request("subscription-templates")["templates"]
                  if t["templateType"] == "XRAY_JSON"}
    while editable:
        for host in plan[2]:
            tid = host.get("xrayJsonTemplateUuid")
            print("  Host", safe(host["remark"]), "/", labels.get(tid, "Unknown" if tid else "Panel default"))
        answer = field("Verify and continue? [y/N/e = edit templates]", "", str.lower,
                       lambda a: a in ("y", "yes", "n", "no", "", "e"), "Choose y, n or e")
        if answer == "e":
            labels = choose_templates(api, plan[2])
            continue
        require(answer in ("y", "yes"), "Recovery paused")
        break
    if not editable:
        require(yes("Verify saved objects and continue this setup?"), "Recovery paused")
    confirm_firewall(plan[1], plan[3], plan[6], plan[5])
    return plan


def provision(api, attach=False, journal=None):
    if journal and journal.data:
        data = journal.data
        require(data["origin"] == [api.host, api.port] and data["attach"] == attach,
                "Unfinished setup. Use the same Panel and menu " + ("7" if data["attach"] else "6"))
        plan = data["plan"]
        print("  Unfinished setup:", *(safe(n["address"]) for n in plan[1]))
        print("  Recorded writes:", *(safe(k) for k in data["done"]))
        review_service(plan[7] if len(plan) > 7 else None)
        if plan[4]:
            print("  Includes replacement of RU profile:", safe(plan[4]["name"]))
        plan = wizard(resume_plan, api, data)
    else:
        while True:
            try:
                plan = wizard(new_plan, api, attach, journal)
                break
            except Problem as exc:
                if str(exc).startswith("Cancelled") or not sys.stdin.isatty():
                    raise
                print("  [!]", exc)
                if not yes("Start setup again without writing?"):
                    raise Problem("Cancelled before writing") from None
    profiles, nodes, hosts, endpoints, reuse, dns, exit_port = copy.deepcopy(plan[:7])
    service = copy.deepcopy(plan[7]) if len(plan) > 7 else None
    if service:
        require(any(o.get("tag") == "EXIT" and o["settings"]["id"] == service["user"]["vlessUuid"]
                    for o in profiles[0]["config"]["outbounds"]), "Service UUID mismatch")
        require(datetime.fromisoformat(service["user"]["expireAt"].replace("Z", "+00:00")) > datetime.now(timezone.utc),
                "Service plan expired. Inspect Panel first.")
    if journal:
        require(all(resolve(d) == ip for d, ip in dns.items()), "DNS changed. Inspect Panel.")
        if journal.data and plan != journal.data["plan"]:
            journal.data["plan"] = plan
            journal.save()
        if not journal.data:
            if reuse:
                saved = {k: reuse[k] for k in ("uuid", "name", "address", "port", "countryCode")}
                cfg = reuse.get("configProfile") or {}
                saved["configProfile"] = dict(activeConfigProfileUuid=cfg.get("activeConfigProfileUuid"),
                                              activeInbounds=[dict(uuid=i["uuid"]) for i in cfg.get("activeInbounds", [])])
                plan = (*plan[:4], saved, *plan[5:])
            journal.data = dict(origin=[api.host, api.port], attach=attach, plan=plan, done={})
            journal.save()
        print("  Until complete, keep this private recovery file:", journal.path)
        print("  If interrupted, repeat the same menu action on this machine.")

    def write(route, body, patch=False):
        if journal:
            return journal.write(api, route, body, patch)
        return object_id(route, api.request(route, body, **({"patch": True} if patch else {})))

    for profile, node in zip(profiles, nodes):
        print("  Checking or creating profile", profile["name"], flush=True)
        pid = write("config-profiles", profile)
        print("  Checking profile inbounds:", profile["name"], flush=True)
        result = api.request(f"config-profiles/{pid}/inbounds")
        rows = result.get("inbounds") if isinstance(result, dict) else result
        if not isinstance(rows, list) or not rows or any(
                not isinstance(i, dict) or not {"uuid", "tag", "port", "profileUuid"} <= i.keys() for i in rows):
            matches = [r for r in api.request("config-profiles")["configProfiles"] if r["uuid"] == pid]
            require(len(matches) == 1 and same_object("config-profiles", matches[0], profile),
                    "Cannot verify created profile. Keep pending.json and inspect Panel.")
            rows = matches[0]["inbounds"]
        require({(i["tag"], i["port"]) for i in rows} ==
                {(i["tag"], i["port"]) for i in profile["config"]["inbounds"]}
                and all(i["profileUuid"] == pid for i in rows), "Unexpected created inbounds")
        ids = {i["tag"]: str(UUID(i["uuid"])) for i in rows}
        node["configProfile"] = dict(activeConfigProfileUuid=pid, activeInbounds=list(ids.values()))
        if node is nodes[0]:
            for host, (tag, _) in zip(hosts, endpoints):
                host["inbound"] = dict(configProfileUuid=pid, configProfileInboundUuid=ids[tag])
    if service:
        print("  Checking exit access", flush=True)
        if service["existing"]:
            inbound_id = exit_inbound_id(api, service["existing"])
            require(inbound_id == service["inbound"], "Existing EU inbound changed")
        else:
            inbound_id, = nodes[1]["configProfile"]["activeInbounds"]
        squad = dict(name=service["squad"], inbounds=[inbound_id])
        print("  Checking or creating squad", squad["name"], flush=True)
        squad_id = write("internal-squads", squad)
        assigned = api.request("internal-squads")["internalSquads"]
        require(any(row["uuid"] == squad_id and same_object("internal-squads", row, squad) for row in assigned),
                "Verify the dedicated squad before creating a user")
        user = dict(service["user"], activeInternalSquads=[squad_id])
        print("  Checking or creating user", user["username"], flush=True)
        user_id = write("users", user)
        actual = api.request("users/by-username/" + user["username"])
        require(actual and object_id("users", actual) == user_id and same_object("users", actual, user),
                "Verify service user and exit access in Panel before continuing")
        print("  Service user verified:", user["username"])
    created = []
    for node in reversed(nodes):
        if node is nodes[0] and reuse:
            uid = str(UUID(reuse["uuid"]))
            current = api.request("nodes/" + uid)
            body = dict(uuid=uid, address=node["address"], configProfile=node["configProfile"])
            require(not current.get("isDisabled") and (snapshot(current) == snapshot(reuse)
                    or (journal and same_object("nodes", current, node))),
                    "RU node changed during setup. Inspect Panel before retrying.")
            require(not any(uid in (h.get("nodes") or []) and not any(
                same_object("hosts", h, dict(host, nodes=[uid])) for host in hosts)
                for h in api.request("hosts")), "New Hosts linked to RU. Inspect Panel.")
            print("  Updating", safe(node["name"]), flush=True)
            require(write("nodes", body, patch=True) == uid, "Unexpected updated node")
        else:
            print("  Creating", node["name"], flush=True)
            uid = write("nodes", node)
        if node is nodes[0]:
            for host in hosts:
                host["nodes"] = [uid]
        created.append(dict(node, uuid=uid))
    for host in hosts:
        print("  Creating host", safe(host["remark"]), flush=True)
        write("hosts", host)
    if journal:
        journal.path.unlink()
    for _ in range(15):
        pending = [n["name"] for n in created if not api.request("nodes/" + n["uuid"])["isConnected"]]
        if not pending:
            print("  Nodes Online. Assign customer access manually and test both routes.")
            return
        time.sleep(3)
    raise Problem("Objects created. Online not confirmed for " + ", ".join(pending))
