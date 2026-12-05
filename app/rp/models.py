"""Tables du module RP. Toutes nouvelles : créées par db.create_all(), aucune migration de colonne sur les tables existantes.

Montants : entiers dans la monnaie du serveur (RP_CURRENCY). Steam ID = identifiant du joueur, vérifié par la connexion Steam du panneau.
Aucune position n'est stockée en continu : seules les amendes gardent le lieu de l'infraction.
"""

import hashlib
import json
import secrets

from app.models import _utcnow
from app.services.database import db

CONSENT_VERSION = 1  # changer le texte des règles RP = nouvelle version = nouvel accord demandé


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class RpPlayer(db.Model):
    __tablename__ = "rp_player"

    steam_id        = db.Column(db.String(32), primary_key=True)
    name            = db.Column(db.String(50), nullable=False)
    lang            = db.Column(db.String(5),  default="fr")
    consent_version = db.Column(db.Integer,    nullable=True)
    consent_at      = db.Column(db.DateTime,   nullable=True)
    balance         = db.Column(db.Integer,    default=0, nullable=False)
    xp              = db.Column(db.Integer,    default=0, nullable=False)
    points          = db.Column(db.Integer,    default=12, nullable=False)   # points de permis
    frozen          = db.Column(db.Boolean,    default=False, nullable=False)
    available       = db.Column(db.Boolean,    default=False, nullable=False)  # disponible pour une mission
    role            = db.Column(db.String(12), nullable=True)                   # None ou « police » (donné par le staff)
    discord_id      = db.Column(db.String(32), unique=True, nullable=True)
    created_at      = db.Column(db.DateTime,   default=_utcnow)

    def consented(self) -> bool:
        return self.consent_version == CONSENT_VERSION


class RpDevice(db.Model):
    """appareil ZCoach lié : seul le haché du jeton est gardé."""
    __tablename__ = "rp_device"

    id         = db.Column(db.Integer, primary_key=True)
    steam_id   = db.Column(db.String(32), db.ForeignKey("rp_player.steam_id"), nullable=False, index=True)
    token_hash = db.Column(db.String(64), unique=True, nullable=False)
    label      = db.Column(db.String(60), default="ZCoach")
    created_at = db.Column(db.DateTime, default=_utcnow)
    last_seen  = db.Column(db.DateTime, nullable=True)
    revoked    = db.Column(db.Boolean, default=False, nullable=False)


class RpLinkCode(db.Model):
    """code court à usage unique : liaison de ZCoach (purpose=device) ou de Discord (purpose=discord)."""
    __tablename__ = "rp_link_code"

    code_hash  = db.Column(db.String(64), primary_key=True)
    purpose    = db.Column(db.String(10), nullable=False)
    steam_id   = db.Column(db.String(32), nullable=True)
    discord_id = db.Column(db.String(32), nullable=True)
    expires_at = db.Column(db.DateTime, nullable=False)

    ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sans 0/O ni 1/I : se recopie sans erreur

    @classmethod
    def new_code(cls) -> str:
        return "".join(secrets.choice(cls.ALPHABET) for _ in range(8))


class RpTransaction(db.Model):
    """grand livre : chaque mouvement d'argent, jamais modifié (une annulation = un mouvement inverse)."""
    __tablename__ = "rp_transaction"

    id         = db.Column(db.Integer, primary_key=True)
    steam_id   = db.Column(db.String(32), db.ForeignKey("rp_player.steam_id"), nullable=False, index=True)
    amount     = db.Column(db.Integer, nullable=False)          # signé : + crédit, − débit
    kind       = db.Column(db.String(20), nullable=False)       # fuel, repair, tow, fine, mission, transfer, purchase, staff, refund, insurance, rental, loan, season
    ref        = db.Column(db.String(40), nullable=True)        # amende #12, mission #3, voiture…
    note       = db.Column(db.String(200), nullable=True)
    actor      = db.Column(db.String(60), nullable=True)        # « système », nom du membre du staff, Steam ID de l'autre joueur
    created_at = db.Column(db.DateTime, default=_utcnow, index=True)


class RpCar(db.Model):
    """catalogue de la concession : clé = nom de voiture tel que lu par l'agent (voir adapters.car_key)."""
    __tablename__ = "rp_car"

    id      = db.Column(db.Integer, primary_key=True)
    key     = db.Column(db.String(64), unique=True, nullable=False)
    label   = db.Column(db.String(80), nullable=False)
    price   = db.Column(db.Integer, nullable=False, default=0)
    klass   = db.Column(db.String(20), nullable=True)
    on_sale = db.Column(db.Boolean, default=True, nullable=False)


class RpOwnership(db.Model):
    __tablename__ = "rp_ownership"

    id        = db.Column(db.Integer, primary_key=True)
    steam_id  = db.Column(db.String(32), db.ForeignKey("rp_player.steam_id"), nullable=False, index=True)
    car_id    = db.Column(db.Integer, db.ForeignKey("rp_car.id"), nullable=False)
    bought_at = db.Column(db.DateTime, default=_utcnow)
    paid      = db.Column(db.Integer, nullable=False, default=0)

    __table_args__ = (db.UniqueConstraint("steam_id", "car_id"),)


class RpZone(db.Model):
    __tablename__ = "rp_zone"

    id         = db.Column(db.Integer, primary_key=True)
    server_id  = db.Column(db.Integer, nullable=True)        # None = tous les serveurs RP
    kind       = db.Column(db.String(12), nullable=False)    # station, radar, garage, dealer, pickup, dropoff, landmark
    name       = db.Column(db.String(60), nullable=False)
    x          = db.Column(db.Float, nullable=False)
    z          = db.Column(db.Float, nullable=False)
    r          = db.Column(db.Float, nullable=False, default=25.0)
    params_json = db.Column(db.Text, default="{}")
    enabled    = db.Column(db.Boolean, default=True, nullable=False)

    KINDS = ("station", "radar", "garage", "dealer", "pickup", "dropoff", "landmark", "toll")

    @property
    def params(self) -> dict:
        try:
            return json.loads(self.params_json or "{}")
        except ValueError:
            return {}


class RpMission(db.Model):
    __tablename__ = "rp_mission"

    id         = db.Column(db.Integer, primary_key=True)
    steam_id   = db.Column(db.String(32), db.ForeignKey("rp_player.steam_id"), nullable=False, index=True)
    kind       = db.Column(db.String(10), nullable=False)
    pickup_id  = db.Column(db.Integer, db.ForeignKey("rp_zone.id"), nullable=False)
    dropoff_id = db.Column(db.Integer, db.ForeignKey("rp_zone.id"), nullable=False)
    reward     = db.Column(db.Integer, nullable=False)
    deadline_s = db.Column(db.Integer, nullable=False)
    state      = db.Column(db.String(10), default="offered", nullable=False)
    paid       = db.Column(db.Integer, nullable=True)
    shocks     = db.Column(db.Integer, default=0)
    harsh      = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=_utcnow, index=True)
    ended_at   = db.Column(db.DateTime, nullable=True)


class RpFine(db.Model):
    __tablename__ = "rp_fine"

    id         = db.Column(db.Integer, primary_key=True)
    steam_id   = db.Column(db.String(32), db.ForeignKey("rp_player.steam_id"), nullable=False, index=True)
    reason     = db.Column(db.String(20), nullable=False)    # speeding, unowned, police…
    amount     = db.Column(db.Integer, nullable=False)
    points     = db.Column(db.Integer, default=0)
    detail     = db.Column(db.String(200), nullable=True)
    x          = db.Column(db.Float, nullable=True)
    z          = db.Column(db.Float, nullable=True)
    state      = db.Column(db.String(10), default="unpaid", nullable=False)  # unpaid, paid, cancelled
    issuer     = db.Column(db.String(60), default="radar")
    created_at = db.Column(db.DateTime, default=_utcnow, index=True)


class RpMessage(db.Model):
    """boîte de réception : relevée par l'agent (téléphone + voix) et visible sur la page du joueur."""
    __tablename__ = "rp_message"

    id           = db.Column(db.Integer, primary_key=True)
    steam_id     = db.Column(db.String(32), db.ForeignKey("rp_player.steam_id"), nullable=False, index=True)
    text         = db.Column(db.String(300), nullable=False)
    spoken       = db.Column(db.Boolean, default=True, nullable=False)
    created_at   = db.Column(db.DateTime, default=_utcnow)
    delivered_at = db.Column(db.DateTime, nullable=True)


class RpTombstone(db.Model):
    """trace laissée par un compte supprimé : empreinte du Steam ID + sanction en cours, rien d'autre (voir economy.delete_player)."""
    __tablename__ = "rp_tombstone"

    key        = db.Column(db.String(64), primary_key=True)
    points     = db.Column(db.Integer, nullable=False, default=0)
    balance    = db.Column(db.Integer, nullable=False, default=0)
    frozen     = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, default=_utcnow)


class RpStamp(db.Model):
    """passeport Eifel : un tampon par lieu (zone « landmark ») où le joueur s'est arrêté."""
    __tablename__ = "rp_stamp"

    id       = db.Column(db.Integer, primary_key=True)
    steam_id = db.Column(db.String(32), db.ForeignKey("rp_player.steam_id"), nullable=False, index=True)
    zone_id  = db.Column(db.Integer, db.ForeignKey("rp_zone.id"), nullable=False)
    at       = db.Column(db.DateTime, default=_utcnow)

    __table_args__ = (db.UniqueConstraint("steam_id", "zone_id"),)


class RpInsurance(db.Model):
    """assurance du joueur : couvre réparations et dépannages jusqu'à « until » (prime payée d'avance, renouvelée à la main)."""
    __tablename__ = "rp_insurance"

    steam_id = db.Column(db.String(32), db.ForeignKey("rp_player.steam_id"), primary_key=True)
    until    = db.Column(db.DateTime, nullable=False)


class RpRental(db.Model):
    """location d'une voiture de la concession : elle compte comme possédée jusqu'à « until » (une ligne par joueur et voiture)."""
    __tablename__ = "rp_rental"

    id       = db.Column(db.Integer, primary_key=True)
    steam_id = db.Column(db.String(32), db.ForeignKey("rp_player.steam_id"), nullable=False, index=True)
    car_id   = db.Column(db.Integer, db.ForeignKey("rp_car.id"), nullable=False)
    until    = db.Column(db.DateTime, nullable=False)

    __table_args__ = (db.UniqueConstraint("steam_id", "car_id"),)


class RpLoan(db.Model):
    """crédit auto : apport payé à l'achat, reste dû + coût du crédit remboursé par prélèvement sur les missions ou à la main.
    Passé « deadline » sans être soldé, la voiture est gagée : elle ne compte plus comme possédée jusqu'au solde."""
    __tablename__ = "rp_loan"

    id         = db.Column(db.Integer, primary_key=True)
    steam_id   = db.Column(db.String(32), db.ForeignKey("rp_player.steam_id"), nullable=False, index=True)
    car_id     = db.Column(db.Integer, db.ForeignKey("rp_car.id"), nullable=False)
    total      = db.Column(db.Integer, nullable=False)          # montant à rembourser au départ
    due        = db.Column(db.Integer, nullable=False)          # reste dû
    deadline   = db.Column(db.DateTime, nullable=False)
    created_at = db.Column(db.DateTime, default=_utcnow)


class RpSeason(db.Model):
    """saison RP : classement sur l'argent gagné (missions, passeport) entre le début et la fin. Saison en cours = ended_at vide."""
    __tablename__ = "rp_season"

    id         = db.Column(db.Integer, primary_key=True)
    started_at = db.Column(db.DateTime, nullable=False, default=_utcnow)
    ended_at   = db.Column(db.DateTime, nullable=True)
    results    = db.Column(db.Text, nullable=True)            # JSON : [{rank, name, score, prize}] du podium, gardé à la clôture
