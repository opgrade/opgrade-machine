"""Administration: learning from graded cards (statistics, new rules version, dataset export)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import yaml
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..auth import audit
from ..config import DEFAULT_RULES_PATH, Settings
from ..grading import load_rules
from ..learning import analyze, collect, export_dataset, propose_rules
from ..orchestration import GradingService
from .auth import client_ip, current_user, require_admin


def learned_rules_path(settings: Settings) -> Path:
    return settings.data_dir / "rules" / "grading_rules.yaml"


def active_rules_path(settings: Settings) -> Path:
    """Rules applied from the learning screen win over the packaged ones (unless an explicit
    OPGRADE_RULES_PATH is configured)."""
    learned = learned_rules_path(settings)
    if settings.rules_path == DEFAULT_RULES_PATH and learned.exists():
        return learned
    return settings.rules_path


class ApplyIn(BaseModel):
    expected_version: str  # rules version the admin looked at: refuse if it changed meanwhile


def build_router(get_db: Callable, settings: Settings, service: GradingService) -> APIRouter:
    router = APIRouter(dependencies=[Depends(require_admin)])

    def current_raw() -> dict:
        with open(service.rules_path, encoding="utf-8") as f:
            return yaml.safe_load(f)

    def report_and_proposal(db: Session) -> tuple[dict, dict | None]:
        report = analyze(collect(db, service.rules), service.rules)
        proposal = propose_rules(current_raw(), report)
        if proposal and proposal["version"] == service.rules.version:
            proposal["version"] += "b"
        return report, proposal

    @router.get("/api/learning")
    def learning(db: Session = Depends(get_db)) -> dict:
        report, proposal = report_and_proposal(db)
        report["proposed_version"] = proposal["version"] if proposal else None
        return report

    @router.post("/api/learning/apply")
    def apply(body: ApplyIn, request: Request, db: Session = Depends(get_db)) -> dict:
        if body.expected_version != service.rules.version:
            raise HTTPException(409, "Les règles ont changé entre-temps : rechargez l'écran.")
        report, proposal = report_and_proposal(db)
        if proposal is None:
            raise HTTPException(409, "Aucun barème à modifier pour l'instant.")
        target = learned_rules_path(settings)
        history = target.parent / "history"
        history.mkdir(parents=True, exist_ok=True)
        previous = service.rules.version
        (history / f"{previous}.yaml").write_text(yaml.safe_dump(current_raw(), sort_keys=False, allow_unicode=True),
                                                  encoding="utf-8")
        header = (f"# Règles OpGrade générées par l'écran Apprentissage le {datetime.now(timezone.utc):%Y-%m-%d} "
                  f"à partir de {report['examples']} gradations (version précédente : {previous}).\n")
        tmp = target.with_suffix(".tmp")
        tmp.write_text(header + yaml.safe_dump(proposal, sort_keys=False, allow_unicode=True), encoding="utf-8")
        new_rules = load_rules(tmp)  # validate before replacing the active file
        tmp.replace(target)
        service.rules, service.rules_path = new_rules, target
        audit(db, current_user(request).username, "rules_updated", target=f"rules:{new_rules.version}",
              details={"previous": previous, "examples": report["examples"],
                       "criteria": proposal["learned_from"]["criteria"]}, ip=client_ip(request))
        db.commit()
        return {"rules_version": new_rules.version, "previous_version": previous}

    @router.get("/api/learning/dataset.zip")
    def dataset(request: Request, db: Session = Depends(get_db)):
        exports = settings.data_dir / "exports"
        for old in exports.glob("opgrade-dataset-*.zip"):  # one export kept at a time (disk space)
            old.unlink(missing_ok=True)
        name = f"opgrade-dataset-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.zip"
        count = export_dataset(db, service.rules, settings.data_dir, exports / name)
        audit(db, current_user(request).username, "dataset_exported", target=name, details={"sessions": count},
              ip=client_ip(request))
        db.commit()
        return FileResponse(exports / name, media_type="application/zip", filename=name)

    return router
