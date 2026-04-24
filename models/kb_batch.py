from datetime import datetime

from core import database


class KBBatch:
    def __init__(self, id=None, name="", description="", items=None, server_ids=None,
                 created_at=None, updated_at=None):
        self.id = id
        self.name = name
        self.description = description
        self.items = list(items or [])
        self.server_ids = list(server_ids or [])
        self.created_at = created_at
        self.updated_at = updated_at

    def save(self):
        now = datetime.now().isoformat(sep=" ", timespec="seconds")
        if self.id is None:
            self.id = database.execute(
                "INSERT INTO kb_batches (name, description, updated_at) VALUES (?, ?, ?)",
                [self.name, self.description, now],
            )
        else:
            database.execute(
                "UPDATE kb_batches SET name=?, description=?, updated_at=? WHERE id=?",
                [self.name, self.description, now, self.id],
            )
            database.execute("DELETE FROM kb_batch_items WHERE batch_id=?", [self.id])
            database.execute("DELETE FROM kb_batch_targets WHERE batch_id=?", [self.id])

        for index, item in enumerate(
            sorted(self.items, key=lambda row: (row.get("order", 1), row.get("kb_number", ""))),
            start=1,
        ):
            database.execute(
                "INSERT INTO kb_batch_items (batch_id, kb_id, kb_number, os_version, file_path, item_order) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    self.id,
                    item.get("id"),
                    item.get("kb_number") or "",
                    item.get("os_version") or "",
                    item.get("file_path") or "",
                    item.get("order", index),
                ],
            )

        for server_id in sorted({sid for sid in self.server_ids if sid}):
            database.execute(
                "INSERT INTO kb_batch_targets (batch_id, server_id) VALUES (?, ?)",
                [self.id, server_id],
            )
        return self.id

    @staticmethod
    def _load_items(batch_id):
        rows = database.fetch_all(
            "SELECT kb_id AS id, kb_number, os_version, file_path, item_order "
            "FROM kb_batch_items WHERE batch_id=? ORDER BY item_order, kb_number",
            [batch_id],
        )
        items = []
        for index, row in enumerate(rows, start=1):
            items.append({
                "id": row.get("id"),
                "kb_number": row.get("kb_number") or "",
                "os_version": row.get("os_version") or "",
                "file_path": row.get("file_path") or "",
                "order": int(row.get("item_order") or index),
            })
        return items

    @staticmethod
    def _load_targets(batch_id):
        rows = database.fetch_all(
            "SELECT server_id FROM kb_batch_targets WHERE batch_id=? ORDER BY server_id",
            [batch_id],
        )
        return [row["server_id"] for row in rows if row.get("server_id")]

    @staticmethod
    def from_row(row):
        batch_id = row["id"]
        return KBBatch(
            id=batch_id,
            name=row.get("name") or "",
            description=row.get("description") or "",
            items=KBBatch._load_items(batch_id),
            server_ids=KBBatch._load_targets(batch_id),
            created_at=row.get("created_at"),
            updated_at=row.get("updated_at"),
        )

    @staticmethod
    def get(batch_id):
        row = database.fetch_one("SELECT * FROM kb_batches WHERE id=?", [batch_id])
        return KBBatch.from_row(row) if row else None

    @staticmethod
    def all():
        rows = database.fetch_all(
            "SELECT b.*, "
            "(SELECT COUNT(*) FROM kb_batch_items bi WHERE bi.batch_id=b.id) AS kb_count, "
            "(SELECT COUNT(*) FROM kb_batch_targets bt WHERE bt.batch_id=b.id) AS server_count "
            "FROM kb_batches b ORDER BY b.updated_at DESC, b.id DESC"
        )
        batches = []
        for row in rows:
            batch = KBBatch.from_row(row)
            batch.kb_count = int(row.get("kb_count") or 0)
            batch.server_count = int(row.get("server_count") or 0)
            batches.append(batch)
        return batches

    @staticmethod
    def delete(batch_id):
        database.execute("DELETE FROM kb_batch_items WHERE batch_id=?", [batch_id])
        database.execute("DELETE FROM kb_batch_targets WHERE batch_id=?", [batch_id])
        database.execute("DELETE FROM kb_batches WHERE id=?", [batch_id])
