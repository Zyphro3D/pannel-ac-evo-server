"""Défauts du relevé de la refonte : réglages communs présentés comme propres à un serveur, événement qui perdait
une partie de la configuration importée, clé de session au champ sans effet, anciens textes de mails."""
import json
import re
from datetime import datetime, timedelta, timezone

import pytest

COMMUNS = {"SERVER_MAX_PLAYERS", "SERVER_DRIVER_PASSWORD", "SERVER_ADMIN_PASSWORD", "SERVER_ENTRY_LIST_PATH",
           "SERVER_RESULTS_PATH"}


def _formulaires(html):
    return re.findall(r"<form\b.*?</form>", html, flags=re.S)


def test_plus_aucun_reglage_commun_sur_lecran_du_serveur(admin_client):
    """Modèle validé le 14/12/2026 : les cinq réglages autrefois globaux (mots de passe, fichier
    d'engagés, dossier de résultats) sont devenus propres au serveur choisi. Ils sont donc postés
    sous « ps_<clé> », et plus aucun formulaire ne les annonce comme valant pour tous les serveurs."""
    html = "".join(admin_client.get(f"/settings?tab={t}").get_data(as_text=True) for t in ("srv", "ent"))
    formulaires = _formulaires(html)
    propre = next(f for f in formulaires if 'name="_server_form"' in f and 'name="srv_name"' in f)
    assert not [k for k in COMMUNS if f'name="{k}"' in propre]
    for k in ("SERVER_ADMIN_PASSWORD", "SERVER_DRIVER_PASSWORD", "SERVER_ENTRY_LIST_PATH",
              "SERVER_RESULTS_PATH"):
        assert f'name="ps_{k}"' in html, k
    assert "Tous les serveurs" not in html


def test_enregistrer_un_serveur_ne_touche_pas_les_reglages_communs(admin_client, monkeypatch):
    import os
    monkeypatch.setenv("SERVER_DRIVER_PASSWORD", "commun")
    admin_client.post("/settings?tab=server", data={"_tab": "server", "_server_form": "db", "srv_name": "Serveur A",
                                                    "SERVER_DRIVER_PASSWORD": "autre"})
    assert os.environ["SERVER_DRIVER_PASSWORD"] == "commun"


def test_cle_de_session_sans_champ_ni_valeur(admin_client):
    html = admin_client.get("/settings?tab=panel").get_data(as_text=True)
    assert "SECRET_KEY" not in html
    assert admin_client.app.config["SECRET_KEY"] not in html


def test_anciens_textes_de_mails_vides_retires(admin_client):
    import app as app_pkg
    p = app_pkg._SETTINGS_PATH
    avant = p.read_bytes() if p.exists() else None
    try:
        p.write_text(json.dumps({"MAIL_TPL_PASSWORD_RESET_H1": "", "MAIL_TPL_PASSWORD_RESET_H2": "Mon texte",
                                 "__last_seen_version": "2.11.2"}), encoding="utf-8")
        app_pkg._load_settings(admin_client.app)
        # un texte écrit par quelqu'un n'est pas effacé, même si plus rien ne le lit
        assert json.loads(p.read_text(encoding="utf-8")) == {"MAIL_TPL_PASSWORD_RESET_H2": "Mon texte",
                                                              "__last_seen_version": "2.11.2"}
    finally:
        p.unlink(missing_ok=True) if avant is None else p.write_bytes(avant)


@pytest.fixture()
def config_source(admin_client):
    """Une configuration de la bibliothèque dont chaque réglage avancé diffère du défaut."""
    from pathlib import Path
    from app.services import server_config as sc
    cfg = sc._default_config()
    cfg["Server"].update(SelectedServerTypeValue="MultiplayerServerListSessionType_UNRANKED",
                         AdminPassword="secret-de-la-config")
    cfg["Event"].update(SelectedInitialGripValue="InitialGrip_OPTIMUM", IdealLineValue="RacingSetting_OFF", DamageRate=40.0,
                        SelectedWeatherBehaviorValue="GameModeSelectionWeatherBehaviour_DYNAMIC",
                        StabilityControlBypass=False, StabilityControl=20.0)
    cfg["Sessions"]["RaceSession"].update(SelectedStartModeValue="RollingStart_Full", MandatoryPitStop=True, PitWindow=900,
                                          CustomPenalties=True, TimePenaltySeconds=12, Hour=21, Length=1800)
    f = Path(admin_client.app.config["CONFIGS_DIR"]) / "source-evenement.json"
    f.write_text(json.dumps(cfg), encoding="utf-8")
    yield f
    f.unlink(missing_ok=True)


def _poster(client, url, **champs):
    quand = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")
    r = client.post(url, data={"title": "Soirée", "date": quand, "mode": "GameModeType_RACE_WEEKEND", "race_h": "0",
                               "race_m": "45", "cars_config_json": "{}", **champs})
    assert r.status_code == 302


def _dernier(client):
    from app.models import Event
    from app.services.server_config import build_config_from_event
    with client.app.app_context():
        e = Event.query.order_by(Event.id.desc()).first()
        return e.id, build_config_from_event(e), e.base_config


def _verifier_repris(cfg):
    ev, course = cfg["Event"], cfg["Sessions"]["RaceSession"]
    assert cfg["Server"]["SelectedServerTypeValue"] == "MultiplayerServerListSessionType_UNRANKED"
    assert (ev["SelectedInitialGripValue"], ev["IdealLineValue"], ev["DamageRate"], ev["StabilityControl"]) == (
        "InitialGrip_OPTIMUM", "RacingSetting_OFF", 40.0, 20.0)
    assert ev["SelectedWeatherBehaviorValue"].endswith("DYNAMIC")
    assert (course["SelectedStartModeValue"], course["MandatoryPitStop"], course["PitWindow"], course["TimePenaltySeconds"],
            course["Hour"]) == ("RollingStart_Full", True, 900, 12, 21)
    # ce que le formulaire de l'événement règle lui-même garde le dernier mot
    assert course["Length"] == 45 * 60 and cfg["Server"]["ServerName"] == "Soirée"


def test_evenement_garde_toute_la_configuration(admin_client, config_source):
    _poster(admin_client, "/events/create", base_config_name=config_source.name)
    i, cfg, brut = _dernier(admin_client)
    _verifier_repris(cfg)
    assert "secret-de-la-config" not in brut and "secret-de-la-config" not in json.dumps(cfg)
    # les réglages repris arrivent jusqu'aux arguments du jeu
    from app.services.config_builder import assist_preset, race_rules
    assert assist_preset(cfg["Event"])["ideal_line"] == "RacingSetting_OFF"
    assert race_rules(cfg["Sessions"]["RaceSession"])["pit_window"] == 900
    # la page de modification dit d'où viennent ces réglages
    assert "source-evenement.json" in admin_client.get(f"/events/{i}/edit").get_data(as_text=True).split('id="ef-base-info"')[1][:900]
    # configuration effacée, événement modifié sans nouvel import : rien n'est perdu
    config_source.unlink()
    _poster(admin_client, f"/events/{i}/edit")
    _verifier_repris(_dernier(admin_client)[1])
    # retour volontaire aux réglages d'origine
    _poster(admin_client, f"/events/{i}/edit", base_config_clear="1")
    assert _dernier(admin_client)[1]["Event"]["SelectedInitialGripValue"] == "InitialGrip_GREEN"


@pytest.mark.parametrize("nom", ["", "absente.json", "../../etc/passwd", "illisible.json"])
def test_evenement_base_invalide_ignoree(admin_client, nom):
    from pathlib import Path
    f = Path(admin_client.app.config["CONFIGS_DIR"]) / "illisible.json"
    f.write_text("[pas du json", encoding="utf-8")
    try:
        _poster(admin_client, "/events/create", base_config_name=nom)
        _i, cfg, brut = _dernier(admin_client)
        assert not brut and cfg["Event"]["SelectedInitialGripValue"] == "InitialGrip_GREEN"
    finally:
        f.unlink()


def test_evenement_garde_lests_et_restricteurs_sans_voiture_chargee(admin_client):
    """#6933 : modifier un événement alors que les voitures du jeu ne sont pas chargées effaçait ses voitures
    autorisées et leurs lests. Le bloc des véhicules n'est alors pas affiché : il ne doit rien écrire."""
    import json as _json

    from app.models import Event
    from app.services.database import db

    reglages = {"ks_ferrari_296_gt3": {"ballast": 40, "restrictor": 10}}
    _poster(admin_client, "/events/create", cars_listed="1", allowed_cars=["ks_ferrari_296_gt3"],
            cars_config_json=_json.dumps(reglages))
    with admin_client.app.app_context():
        e = Event.query.order_by(Event.id.desc()).first()
        i = e.id
        assert _json.loads(e.cars_config) == reglages and _json.loads(e.allowed_cars) == ["ks_ferrari_296_gt3"]

    # même écran, mais sans le bloc des véhicules (aucune voiture chargée) : les réglages restent
    _poster(admin_client, f"/events/{i}/edit")
    with admin_client.app.app_context():
        e = db.session.get(Event, i)
        assert _json.loads(e.cars_config) == reglages, "les lests ont été effacés"
        assert _json.loads(e.allowed_cars) == ["ks_ferrari_296_gt3"], "les voitures autorisées ont été effacées"

    # le bloc affiché et vidé volontairement, lui, écrit bien
    _poster(admin_client, f"/events/{i}/edit", cars_listed="1", cars_config_json="{}")
    with admin_client.app.app_context():
        e = db.session.get(Event, i)
        assert _json.loads(e.cars_config) == {} and _json.loads(e.allowed_cars) == []


def test_evenement_en_freeroam_garde_son_mode(admin_client):
    """#6934 : le formulaire ne proposait que Libre et Race Weekend, alors que le modèle, les notifications et la
    fabrique de configuration connaissent déjà le freeroam. Importer une configuration freeroam perdait son mode."""
    from app.services.config_builder import FREEROAM_TYPE

    page = admin_client.get("/events/create").get_data(as_text=True)
    assert FREEROAM_TYPE in page, "le mode freeroam n'est pas proposé"

    _poster(admin_client, "/events/create", mode=FREEROAM_TYPE)
    i, cfg, _brut = _dernier(admin_client)
    assert cfg["Event"]["SelectedSessionTypeValue"] == FREEROAM_TYPE
    # et l'écran de modification le réaffiche comme choisi
    html = admin_client.get(f"/events/{i}/edit").get_data(as_text=True)
    bloc = html.split('id="mode-select"')[1].split("</select>")[0]
    assert re.search(rf'value="{FREEROAM_TYPE}"[^>]*selected', bloc), "le mode freeroam n'est pas resélectionné"


@pytest.mark.parametrize("circuit, affiche", [("", ""), ("Brands Hatch|GP|GP Time Attack|3916", "Brands Hatch — GP")])
def test_evenement_en_freeroam_annonce_la_carte_eifel(admin_client, circuit, affiche):
    """Le freeroam se joue toujours sur l'Eifel, absent de la liste des circuits : l'événement gardait le circuit
    affiché dans la liste, ou rien après un import, et l'annonçait aux joueurs (page publique, mails, Discord)."""
    from app.models import Event
    from app.services.config_builder import FREEROAM_TRACK_VALUE, FREEROAM_TYPE

    _poster(admin_client, "/events/create", mode=FREEROAM_TYPE, circuit=circuit, circuit_display=affiche)
    with admin_client.app.app_context():
        e = Event.query.order_by(Event.id.desc()).first()
        assert (e.circuit, e.circuit_display) == (FREEROAM_TRACK_VALUE, "Eifel — Freeroam")
