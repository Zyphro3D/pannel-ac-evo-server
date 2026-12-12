"""Photos des voitures sur la page joueur RP, carte Eifel dans la page Circuits."""
import json


def test_photos_voitures_rp(admin_client, tmp_path, monkeypatch):
    from app.models import CarMeta
    from app.rp import catalogue
    from app.rp.models import RpCar
    from app.services.database import db
    app = admin_client.app
    monkeypatch.setitem(app.config, "MODS_DIR", str(tmp_path))
    for nom, couverture in (("avec", True), ("sans", False)):
        (tmp_path / f"{nom}.kspkg").write_bytes(b"x")
        (tmp_path / f"{nom}.json").write_text(json.dumps({"cars": [{"name": nom, "display_name": f"Mod {nom}"}]}), encoding="utf-8")
        if couverture:
            (tmp_path / f"{nom}.cover.webp").write_bytes(b"x")
    with app.test_request_context():
        db.session.add(CarMeta(slug="essai_gti_mech_1", display_name="Essai GTI - Standard", image_path="cars/essai.webp"))
        db.session.flush()
        cars = [RpCar(id=1, key="essaigti", label="Essai GTI"), RpCar(id=2, key="modele_mod", label="Mod avec"),
                RpCar(id=3, key="autre_mod", label="Mod sans")]
        img = catalogue.photos(cars)
        db.session.rollback()
    assert img[1].startswith("/media/cars/essai.webp")
    assert img[2].endswith("/mods/avec.kspkg/cover")
    assert 3 not in img


def test_eifel_dans_les_circuits(admin_client, monkeypatch):
    import app as app_pkg
    from app.models import TrackMeta
    from app.services import server_config
    from app.services.database import db
    ev = [{"track": "Eifel", "layout": "Freeroam", "event_name": "Freeroam", "track_length": 0}]
    monkeypatch.setattr(server_config, "load_events", lambda mode="practice": ev if mode == "freeroam" else [])
    with admin_client.app.app_context():
        app_pkg._sync_track_meta(db)
        t = TrackMeta.query.filter_by(track_name="Eifel").one()
        assert t.image_path == "circuits/eifel.webp"
        t.image_path = "circuits/disparue.png"   # fichier absent : la photo livrée revient
        db.session.commit()
        app_pkg._sync_track_meta(db)
        assert TrackMeta.query.filter_by(track_name="Eifel").one().image_path == "circuits/eifel.webp"
        db.session.delete(TrackMeta.query.filter_by(track_name="Eifel").one())
        db.session.commit()
