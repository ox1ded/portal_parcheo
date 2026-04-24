from core import database


class KB:
    def __init__(self, id=None, os_version="", kb_number="", file_path="", requires_reboot=False):
        self.id = id
        self.os_version = os_version
        self.kb_number = kb_number
        self.file_path = file_path
        self.requires_reboot = requires_reboot

    def save(self):
        if self.id is None:
            self.id = database.execute(
                "INSERT INTO kb_repository (os_version, kb_number, file_path, requires_reboot) "
                "VALUES (?, ?, ?, ?)",
                [self.os_version, self.kb_number, self.file_path, int(bool(self.requires_reboot))],
            )
        else:
            database.execute(
                "UPDATE kb_repository SET os_version=?, kb_number=?, file_path=?, requires_reboot=? WHERE id=?",
                [self.os_version, self.kb_number, self.file_path, int(bool(self.requires_reboot)), self.id],
            )
        return self.id

    @staticmethod
    def from_row(row):
        return KB(
            id=row["id"], os_version=row["os_version"], kb_number=row["kb_number"],
            file_path=row["file_path"], requires_reboot=bool(row["requires_reboot"]),
        )

    @staticmethod
    def all():
        rows = database.fetch_all("SELECT * FROM kb_repository ORDER BY os_version, kb_number")
        return [KB.from_row(r) for r in rows]

    @staticmethod
    def by_os(os_version):
        rows = database.fetch_all(
            "SELECT * FROM kb_repository WHERE os_version=? ORDER BY kb_number",
            [os_version],
        )
        return [KB.from_row(r) for r in rows]

    @staticmethod
    def delete(kb_id):
        database.execute("DELETE FROM kb_repository WHERE id=?", [kb_id])