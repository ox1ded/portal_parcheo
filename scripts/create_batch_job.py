import argparse
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import database
from core.scheduler import JobScheduler
from models.job import Job
from models.kb_batch import KBBatch


def _resolve_server(target):
    if str(target).isdigit():
        row = database.fetch_one("SELECT * FROM servers WHERE id=?", [int(target)])
        if row:
            return row
    row = database.fetch_one("SELECT * FROM servers WHERE name=?", [target])
    if row:
        return row
    raise SystemExit(f"No existe el servidor '{target}' en la DB.")


def _resolve_when(delay_minutes):
    when = datetime.now() + timedelta(minutes=float(delay_minutes or 0))
    return when.isoformat(sep=" ", timespec="seconds")


def _print_job_row(prefix, row):
    payload = {
        "id": row.get("id"),
        "status": row.get("status"),
        "progress_pct": row.get("progress_pct"),
        "status_detail": row.get("status_detail"),
        "scheduled_time": row.get("scheduled_time"),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "external_run_id": row.get("external_run_id"),
    }
    print(prefix)
    print(json.dumps(payload, indent=2, ensure_ascii=True, default=str))


def main():
    parser = argparse.ArgumentParser(description="Crea un job del portal a partir de un lote KB.")
    parser.add_argument("server", help="ID o nombre del servidor")
    parser.add_argument("--batch-id", required=True, type=int, help="ID del lote KB")
    parser.add_argument("--action", choices=["apply", "copy"], default="apply", help="Tipo de job")
    parser.add_argument(
        "--method",
        choices=["powercli"],
        default="powercli",
        help="Metodo de ejecucion (solo PowerCLI).",
    )
    parser.add_argument("--delay-minutes", type=float, default=0, help="Retraso antes de ejecutar")
    parser.add_argument("--auto-reboot", action="store_true", help="Solo para apply")
    parser.add_argument("--dispatch", action="store_true", help="Despacha y espera el job desde este script")
    parser.add_argument("--wait-timeout", type=int, default=3600, help="Segundos maximos al esperar")
    args = parser.parse_args()

    server = _resolve_server(args.server)
    batch = KBBatch.get(args.batch_id)
    if not batch:
        raise SystemExit(f"No existe el lote KB #{args.batch_id}.")
    if not batch.items:
        raise SystemExit(f"El lote KB #{args.batch_id} no tiene KBs.")

    action_type = "Aplicar KB(s)" if args.action == "apply" else "Copiar KB(s)"
    params = {
        "kbs": batch.items,
        "execution_method": args.method,
        "batch_id": batch.id,
    }
    if args.action == "apply":
        params["auto_reboot"] = bool(args.auto_reboot)

    job = Job(
        server_id=server["id"],
        batch_id=batch.id,
        action_type=action_type,
        executor_method=args.method,
        parameters=params,
        scheduled_time=_resolve_when(args.delay_minutes),
        status="pendiente",
        progress_pct=0,
        status_detail="Pendiente por ejecutar.",
    )
    try:
        job_id = job.save()
    except Exception as exc:
        print("JOB_CREATE_FAILED")
        print(f"No se pudo crear el job en la DB: {exc}")
        return 2

    row = database.fetch_one("SELECT * FROM jobs WHERE id=?", [job_id])
    print("JOB_CREATED")
    print(json.dumps({
        "job_id": job_id,
        "server_id": server["id"],
        "server_name": server.get("name"),
        "batch_id": batch.id,
        "action_type": action_type,
        "executor_method": args.method,
        "scheduled_time": row.get("scheduled_time"),
    }, indent=2, ensure_ascii=True, default=str))

    if not args.dispatch:
        return 0

    scheduler = JobScheduler()
    scheduler.run_pending()

    deadline = time.monotonic() + max(30, int(args.wait_timeout or 0))
    last_snapshot = None
    while time.monotonic() <= deadline:
        row = database.fetch_one("SELECT * FROM jobs WHERE id=?", [job_id])
        if not row:
            print("El job ya no existe.")
            return 3

        snapshot = (
            row.get("status"),
            row.get("progress_pct"),
            row.get("status_detail"),
            row.get("external_run_id"),
        )
        if snapshot != last_snapshot:
            _print_job_row("\nJOB_STATUS", row)
            last_snapshot = snapshot

        if row.get("status") in {"completed", "failed"}:
            log_row = database.fetch_one(
                "SELECT details FROM logs WHERE job_id=? ORDER BY id DESC LIMIT 1",
                [job_id],
            )
            if log_row and log_row.get("details"):
                print("\nLATEST_LOG")
                print(log_row["details"])
            return 0 if row.get("status") == "completed" else 1

        time.sleep(2)

    print("\nTIMEOUT")
    print(f"El job #{job_id} no termino dentro de {args.wait_timeout}s.")
    return 4


if __name__ == "__main__":
    sys.exit(main())
