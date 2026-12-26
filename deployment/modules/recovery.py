"""Private, local write journal. Never serialize the API client or credentials."""
import fcntl
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

if __package__:
    from .panel import require, safe, yes
else:
    from panel import require, safe, yes


def object_id(route, row):
    require(isinstance(row, dict), "Unexpected response for " + safe(route) + ". Keep pending.json.")
    # Remnawave 3.4 users have a numeric id. vlessUuid is a credential.
    if route == "users" and "id" in row:
        require(type(row["id"]) is int and row["id"] > 0, "Invalid Panel user ID. Keep pending.json.")
        return row["id"]
    require(isinstance(row.get("uuid"), str) and row["uuid"],
            "Missing object ID for " + safe(route) + ". Keep pending.json and check Panel.")
    return str(UUID(row["uuid"]))


class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.data = {}

    def __enter__(self):
        folder = self.path.parent
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(not folder.is_symlink() and folder.stat().st_uid == os.geteuid()
                and not folder.stat().st_mode & 0o077, "Unsafe recovery directory")
        self.lock = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self.path.exists():
                self.data = json.loads(self.path.read_text())
        except BaseException:
            os.close(self.lock)
            raise
        return self

    def __exit__(self, *exc):
        os.close(self.lock)

    def save(self):
        with NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as f:
            json.dump(self.data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, self.path)
        os.fsync(self.lock)

    def write(self, api, route, body, patch=False):
        key = route + "/" + (str(body["port"]) if route == "hosts" else
                             body["uuid"] if patch else body["username"] if route == "users" else body["name"])
        done = self.data["done"]
        if key in done or self.data.get("pending") == key:
            if route == "users":
                found = api.request("users/by-username/" + body["username"])
                rows = [found] if found else []
            else:
                rows = api.request(route)
            if route == "internal-squads":
                rows = rows["internalSquads"]
            if route == "config-profiles":
                rows = rows["configProfiles"]
            if route == "hosts":
                matches = [r for r in rows if r["address"] == body["address"] and r["port"] == body["port"]]
            elif route == "users":
                matches = rows
            elif patch:
                matches = [r for r in rows if r["uuid"] == body["uuid"]]
            else:
                matches = [r for r in rows if r["name"] == body["name"] or
                           (route == "nodes" and r["address"] == body["address"])]
            require(len(matches) <= 1, "Ambiguous recovery target. Inspect Panel.")
            if matches and same_object(route, matches[0], body):
                uid = object_id(route, matches[0])
                require(done.get(key, uid) == uid, "Object replaced. Inspect Panel.")
                done[key] = uid
                if self.data.get("pending") == key:
                    self.data.pop("pending")
                    self.save()
                print("  Verified", safe(key))
                return uid
            require(key not in done and (not matches or patch), "Object changed. Inspect Panel.")
            require(yes("Previous write unconfirmed. Verify absence in Panel and retry " + safe(key) + "?"),
                    "Recovery paused")
        self.data["pending"] = key
        self.save()
        response = api.request(route, body, **({"patch": True} if patch else {}))
        if route == "config-profiles" and (not isinstance(response, dict) or not response.get("uuid")):
            # One read after an ambiguous response. Never repeat the POST automatically.
            rows = api.request(route)["configProfiles"]
            matches = [r for r in rows if r["name"] == body["name"] and same_object(route, r, body)]
            require(len(matches) == 1, "Profile creation unconfirmed. Keep pending.json and check Panel.")
            response = matches[0]
        uid = object_id(route, response)
        require(not patch or uid == body["uuid"], "Unexpected node ID")
        done[key] = uid
        self.data.pop("pending")
        self.save()
        return uid


def linked_ids(items):
    return {str(UUID(item["uuid"] if isinstance(item, dict) else item)) for item in items}


def same_object(route, row, body):
    if route == "users":
        return (row["username"] == body["username"] and row["vlessUuid"] == body["vlessUuid"]
                and row["status"] == "ACTIVE" and row["trafficLimitBytes"] == body["trafficLimitBytes"]
                and row["expireAt"] == body["expireAt"]
                and linked_ids(row["activeInternalSquads"]) == set(body["activeInternalSquads"]))
    if route == "internal-squads":
        return row["name"] == body["name"] and linked_ids(row["inbounds"]) == set(body["inbounds"])
    if route == "nodes":
        a, b = row["configProfile"], body["configProfile"]
        return (not row.get("isDisabled") and row["address"] == body["address"]
                and all(row.get(k) == body[k] for k in ("name", "port", "countryCode") if k in body)
                and a["activeConfigProfileUuid"] == b["activeConfigProfileUuid"]
                and linked_ids(a["activeInbounds"]) == set(b["activeInbounds"]))
    if route == "hosts":
        return (all(row.get(k) == body[k] for k in ("address", "port", "remark", "sni", "nodes"))
                and row.get("xrayJsonTemplateUuid") == body.get("xrayJsonTemplateUuid")
                and all(row["inbound"].get(k) == v for k, v in body["inbound"].items()))
    return row["config"] == body["config"]
