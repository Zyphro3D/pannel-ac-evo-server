"""Rattrapage des résultats : fichiers results/server-<id> importés si le POST de fin de séance manque,
sans doublon quand la même séance est arrivée par les deux chemins (octets différents)."""
import json
import time

from helpers import _session


def _write(tmp_path, sid, name, data, pretty=True):
    d = tmp_path / "results" / f"server-{sid}"
    d.mkdir(parents=True, exist_ok=True)
    f = d / name
    f.write_text(json.dumps(data, indent=2 if pretty else None), encoding="utf-8")
    return f


def _rows(track):
    from app.models import SessionResult
    return SessionResult.query.filter_by(track=track).all()


def test_fichier_double_d_un_post_ignore_et_fichier_manquant_importe(admin_client, tmp_path, monkeypatch):
    from app.models import SessionResult
    from app.services import process_manager, results_parser as rp
    from app.services.database import db
    app = admin_client.app
    with app.app_context():
        recue = _session(race=False)
        recue["track_name"] = "Rattrapage A"
        parsed = rp.parse_result_file(recue)
        raw = json.dumps(recue)                      # forme réécrite par le webhook
        import hashlib
        db.session.add(SessionResult(raw_json=raw, raw_json_hash=hashlib.sha256(raw.encode()).hexdigest(),
                                     source="webhook", track=parsed["track"], session_type=parsed["session_type"],
                                     server_id=7))
        db.session.commit()
        _write(tmp_path, 7, "result_1.json", recue)          # même séance, autre formatage
        manquee = _session(race=True)
        manquee["track_name"] = "Rattrapage A"
        monkeypatch.setattr(process_manager, "get_server_raw_state",
                            lambda sid: {"config": "cfg.json", "run_id": "run-7", "started_at": time.time() - 60})
        _write(tmp_path, 7, "result_2.json", manquee)         # POST raté : seulement le fichier

        assert rp.scan_results_dirs(str(tmp_path)) == 1
        rows = _rows(parsed["track"])
        assert len(rows) == 2
        neuve = [r for r in rows if r.source == "file"][0]
        assert neuve.server_id == 7 and neuve.run_id == "run-7" and neuve.config_name == "cfg.json"
        assert rp.scan_results_dirs(str(tmp_path)) == 0      # repassage : rien de plus


def test_fichier_anterieur_au_lancement_sans_run(admin_client, tmp_path, monkeypatch):
    from app.services import process_manager, results_parser as rp
    app = admin_client.app
    with app.app_context():
        data = _session()
        data["track_name"] = "Rattrapage B"
        f = _write(tmp_path, 3, "result_old.json", data, pretty=False)
        ancien = time.time() - 3600
        import os
        os.utime(f, (ancien, ancien))
        monkeypatch.setattr(process_manager, "get_server_raw_state",
                            lambda sid: {"config": "x.json", "run_id": "run-actuel", "started_at": time.time() - 60})
        assert rp.scan_results_dirs(str(tmp_path)) == 1
        r = _rows(rp.parse_result_file(data)["track"])[0]
        assert r.server_id == 3 and r.run_id is None and r.config_name is None


def test_post_apres_le_fichier_reconnu_comme_double(admin_client, tmp_path, monkeypatch):
    from app.services import process_manager, results_parser as rp
    app = admin_client.app
    with app.app_context():
        data = _session()
        data["track_name"] = "Rattrapage C"
        monkeypatch.setattr(process_manager, "get_server_raw_state", lambda sid: {})
        _write(tmp_path, 4, "result_c.json", data)
        assert rp.scan_results_dirs(str(tmp_path)) == 1
        parsed = rp.parse_result_file(data)
        assert rp.same_session_exists(json.loads(json.dumps(data)), parsed, 4)
        assert not rp.same_session_exists(data, parsed, 5)        # autre serveur : pas un doublon
