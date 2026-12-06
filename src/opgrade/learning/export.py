"""Training dataset export: rectified images + labels, WITHOUT any client information (Loi 25).

Layout of the zip:
    labels.jsonl                 one line per session (card, measurements, defects, grades)
    images/<session uuid>/...    rectified images, one per face and lighting
    README.txt
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from sqlalchemy.orm import Session

from ..data.models import GradingSession
from ..grading.engine import GradingRules
from .analysis import collect

README = """Jeu de données OpGrade (apprentissage)
Une ligne de labels.jsonl par gradation terminée, réelle, calibrée et non marquée « essai ».
Aucun renseignement client : ni nom, ni coordonnées, ni commande, ni opérateur.
human_subgrades = notes retenues par l'opérateur ; reference = note d'une compagnie de gradation
(PSA, BGS, CGC...) si la carte en avait une. Images redressées à 10 px/mm.
"""


def session_label(gs: GradingSession) -> dict:
    card = gs.card
    return {
        "session": gs.uuid,
        "machine_id": gs.machine_id,
        "rules_version": gs.rules_version,
        "model_version": gs.model_version,
        "calibration_id": gs.calibration_id,
        "completed_at": gs.completed_at.isoformat() if gs.completed_at else None,
        "card": {
            "type": card.card_type.code, "name": card.name, "set_name": card.set_name,
            "number": card.card_number, "year": card.year, "language": card.language, "rarity": card.rarity,
            "external_source": card.external_source, "external_id": card.external_id,
        },
        "reference": ({"company": card.reference_company, "grade": card.reference_grade}
                      if card.reference_grade is not None else None),
        "final_grade": gs.final_grade,
        "human_subgrades": {s.criterion: {"value": s.value, "source": s.source,
                                          "machine_value": (s.details or {}).get("auto_value")}
                            for s in gs.subgrades},
        "measurements": [{"side": m.side, "name": m.name, "value": m.value, "unit": m.unit} for m in gs.measurements],
        "defects": [{k: getattr(d, k) for k in ("side", "criterion", "kind", "location", "x_mm", "y_mm", "w_mm",
                                                 "h_mm", "length_mm", "area_mm2", "severity", "lighting")}
                    for d in gs.defects],
        "images": sorted({f"images/{gs.uuid}/{Path(c.warped_path).name}" for c in gs.captures}),
    }


def export_dataset(db: Session, rules: GradingRules, data_dir: Path, out: Path) -> int:
    """Write the zip to `out`; returns the number of sessions exported."""
    data = collect(db, rules)
    ids = {e.session_id for e in data.examples}
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as zf:  # PNGs are already compressed
        zf.writestr("README.txt", README)
        lines = []
        for sid in sorted(ids):
            gs = db.get(GradingSession, sid)
            lines.append(json.dumps(session_label(gs), ensure_ascii=False, default=str))
            for c in gs.captures:
                src = data_dir / c.warped_path
                if src.exists():
                    zf.write(src, f"images/{gs.uuid}/{src.name}")
        zf.writestr("labels.jsonl", "\n".join(lines) + ("\n" if lines else ""))
    return len(ids)
