"""Skill versions, manual protection and independent execution evidence."""
import json
import time
import uuid

from x_claw.skills.schema import SkillDefinition


class SkillStore:
    def __init__(self, sessions):
        self.sessions = sessions
        self._call = sessions._call

    @staticmethod
    def _decode(row):
        if row is None:
            return None
        item = dict(row)
        for field in ("definition", "validation", "source_ids", "triggers"):
            column = field + "_json"
            if column in item:
                item[field] = json.loads(item.pop(column) or "null")
        return item

    async def list(self, *, include_deleted=False):
        return await self._call(lambda db: [self._decode(row) for row in db.execute(
            "SELECT * FROM skills" + ("" if include_deleted else " WHERE deleted=0") + " ORDER BY updated_at DESC,id")])

    async def get(self, skill_id):
        return await self._call(lambda db: self._decode(db.execute("SELECT * FROM skills WHERE id=? AND deleted=0", (skill_id,)).fetchone()))

    async def save(self, definition, *, status="candidate", manual=True, skill_id=None,
                   expected_version=None, validation=None, source_ids=None, job=None):
        definition = SkillDefinition.model_validate(definition).model_dump()
        if status not in {"candidate", "active", "disabled"}:
            raise ValueError("Invalid skill status")
        now = time.time()
        def save(db):
            db.execute("BEGIN IMMEDIATE")
            if job and not db.execute("SELECT 1 FROM skill_jobs WHERE id=? AND claim_token=? AND status='running' AND lease_until>?",
                                     (job["id"], job["claim_token"], now)).fetchone():
                return None
            row = db.execute("SELECT * FROM skills WHERE " + ("id=?" if skill_id else "name=?"),
                             (skill_id or definition["name"],)).fetchone()
            if skill_id and row is None:
                raise KeyError("Skill not found")
            if expected_version is not None and ((row is None and expected_version != 0) or (row is not None and row["version"] != expected_version)):
                if manual:
                    raise ValueError("Skill version changed; refresh before editing")
                return None
            if row and definition["name"] != row["name"]:
                raise ValueError("Skill name cannot be changed")
            if not manual:
                # A pending proposal must not replace a manual edit, disabled skill, or deletion.
                if row and (row["manual"] or row["deleted"] or row["status"] == "disabled"):
                    return None
                proposed = set(definition["triggers"])
                for protected in db.execute("SELECT name,triggers_json FROM skills WHERE deleted=1 OR manual=1 OR status='disabled'"):
                    if protected["name"] == definition["name"] or proposed.intersection(json.loads(protected["triggers_json"])):
                        return None
            ids = list(dict.fromkeys(source_ids or []))
            origins = []
            if ids:
                origins = db.execute("SELECT id,session_id FROM skill_experiences WHERE id IN (" + ",".join("?" for _ in ids) + ")", ids).fetchall()
                found = {item["id"] for item in origins}
                if not set(ids).issubset(found):
                    return None
            encoded = json.dumps(definition, ensure_ascii=False, sort_keys=True)
            if row and row["definition_json"] == encoded and row["status"] == status and not row["deleted"] and bool(row["manual"]) == manual:
                return self._decode(row)
            identity = row["id"] if row else str(uuid.uuid4())
            version = row["version"] + 1 if row else 1
            report = json.dumps(validation or {}, ensure_ascii=False)
            sources = json.dumps(ids)
            triggers = json.dumps(definition["triggers"], ensure_ascii=False)
            if row:
                db.execute("UPDATE skills SET version=?,status=?,manual=?,deleted=0,definition_json=?,validation_json=?,source_ids_json=?,triggers_json=?,updated_at=? WHERE id=?",
                           (version, status, int(manual), encoded, report, sources, triggers, now, identity))
            else:
                db.execute("INSERT INTO skills VALUES (?,?,?,?,?,0,?,?,?,?,?,?)",
                           (identity, definition["name"], version, status, int(manual), encoded, report, sources, triggers, now, now))
            db.execute("INSERT INTO skill_versions VALUES (?,?,?,?,?,?)", (identity, version, encoded, report, sources, now))
            db.executemany("INSERT OR IGNORE INTO skill_sources VALUES (?,?,?)", [(identity, item["id"], item["session_id"]) for item in origins])
            db.execute("DELETE FROM skill_embeddings WHERE skill_id=?", (identity,))
            return self._decode(db.execute("SELECT * FROM skills WHERE id=?", (identity,)).fetchone())
        return await self._call(save)

    async def versions(self, skill_id):
        return await self._call(lambda db: [self._decode(row) for row in db.execute(
            "SELECT * FROM skill_versions WHERE skill_id=? ORDER BY version DESC", (skill_id,))])

    async def restore(self, skill_id, version, *, expected_version):
        versions = await self.versions(skill_id)
        old = next((item for item in versions if item["version"] == version), None)
        if old is None:
            raise KeyError("Skill version not found")
        return await self.save(old["definition"], skill_id=skill_id, expected_version=expected_version,
                               status="candidate", manual=True, validation={"restored_from": version})

    async def delete(self, skill_id):
        def delete(db):
            changed = db.execute("UPDATE skills SET deleted=1,status='disabled',manual=1,definition_json=NULL,validation_json='{}',source_ids_json='[]',version=version+1,updated_at=? WHERE id=? AND deleted=0", (time.time(), skill_id)).rowcount
            if changed:
                db.execute("DELETE FROM skill_versions WHERE skill_id=?", (skill_id,))
                db.execute("DELETE FROM skill_embeddings WHERE skill_id=?", (skill_id,))
                db.execute("DELETE FROM skill_sources WHERE skill_id=?", (skill_id,))
            return bool(changed)
        return await self._call(delete)

    @staticmethod
    def _experience(row):
        item = dict(row)
        item["calls"] = json.loads(item.pop("calls_json"))
        item["recalled_skills"] = json.loads(item.pop("recalled_json"))
        return item

    async def experiences(self, limit=20, *, before=None, predicate=None):
        def fetch(db):
            if limit <= 0:
                return []
            sql = "SELECT * FROM skill_experiences"
            args = []
            if before is not None:
                sql += " WHERE created_at<?"
                args.append(before)
            sql += " ORDER BY created_at DESC,id"
            if predicate is None:
                sql += " LIMIT ?"
                args.append(limit)
            result = []
            for row in db.execute(sql, args):
                item = self._experience(row)
                if predicate is None or predicate(item):
                    result.append(item)
                    if len(result) >= limit:
                        break
            return result
        return await self._call(fetch)

    async def experience(self, experience_id):
        def get(db):
            row = db.execute("SELECT * FROM skill_experiences WHERE id=?", (experience_id,)).fetchone()
            return self._experience(row) if row else None
        return await self._call(get)

    async def save_vector(self, skill_id, version, model_id, vector):
        def save(db):
            row = db.execute("SELECT 1 FROM skills WHERE id=? AND version=? AND deleted=0", (skill_id, version)).fetchone()
            if row:
                db.execute("INSERT OR REPLACE INTO skill_embeddings VALUES (?,?,?,?)", (skill_id, version, model_id, json.dumps(vector)))
            return bool(row)
        return await self._call(save)

    async def vectors(self, model_id):
        return await self._call(lambda db: {row["skill_id"]: json.loads(row["vector_json"]) for row in db.execute(
            "SELECT e.* FROM skill_embeddings e JOIN skills s ON s.id=e.skill_id AND s.version=e.version WHERE e.model_id=? AND s.deleted=0 AND s.status='active'", (model_id,))})
