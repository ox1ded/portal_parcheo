from core import database


class Server:
    def __init__(self, id=None, name="", ip="", domain="", is_virtual=False,
                 in_vcenter=False, vcenter_vm_name="",
                 connection_method="", last_check=None):
        self.id = id
        self.name = name
        self.ip = ip
        self.domain = domain
        self.is_virtual = is_virtual
        self.in_vcenter = in_vcenter
        self.vcenter_vm_name = vcenter_vm_name
        self.connection_method = connection_method
        self.last_check = last_check

    def save(self):
        if self.id is None:
            self.id = database.execute(
                "INSERT INTO servers "
                "(name, ip, domain, is_virtual, in_vcenter, vcenter_vm_name, connection_method, last_check) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    self.name,
                    self.ip,
                    self.domain,
                    int(bool(self.is_virtual)),
                    int(bool(self.in_vcenter)),
                    self.vcenter_vm_name,
                    self.connection_method,
                    self.last_check,
                ],
            )
        else:
            database.execute(
                "UPDATE servers SET name=?, ip=?, domain=?, is_virtual=?, in_vcenter=?, "
                "vcenter_vm_name=?, connection_method=?, last_check=? WHERE id=?",
                [
                    self.name,
                    self.ip,
                    self.domain,
                    int(bool(self.is_virtual)),
                    int(bool(self.in_vcenter)),
                    self.vcenter_vm_name,
                    self.connection_method,
                    self.last_check,
                    self.id,
                ],
            )
        return self.id

    @staticmethod
    def from_row(row):
        return Server(
            id=row["id"], name=row["name"], ip=row["ip"], domain=row["domain"],
            is_virtual=bool(row["is_virtual"]),
            in_vcenter=bool(row.get("in_vcenter")),
            vcenter_vm_name=row.get("vcenter_vm_name") or "",
            connection_method=row["connection_method"],
            last_check=row["last_check"],
        )

    @staticmethod
    def all():
        rows = database.fetch_all("SELECT * FROM servers ORDER BY name")
        return [Server.from_row(r) for r in rows]

    @staticmethod
    def get(server_id):
        row = database.fetch_one("SELECT * FROM servers WHERE id=?", [server_id])
        return Server.from_row(row) if row else None

    @staticmethod
    def delete(server_id):
        database.execute("DELETE FROM kb_batch_targets WHERE server_id=?", [server_id])
        database.execute("DELETE FROM server_kb_files WHERE server_id=?", [server_id])
        database.execute("DELETE FROM kb_copy_status WHERE server_id=?", [server_id])
        database.execute("DELETE FROM post_patch_data WHERE server_id=?", [server_id])
        database.execute("DELETE FROM pre_patch_data WHERE server_id=?", [server_id])
        database.execute("UPDATE jobs SET server_id=NULL WHERE server_id=?", [server_id])
        database.execute("DELETE FROM servers WHERE id=?", [server_id])
