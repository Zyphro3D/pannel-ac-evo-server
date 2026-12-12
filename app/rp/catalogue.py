"""Concession prête à l'emploi : voitures de route du jeu (noms relevés en 0.9.x, sans la variante) et leur prix.

Échelle : budget de départ 10 000, une heure de missions rapporte environ 10 000. Cinq voitures de base rentrent dans le budget,
la deuxième voiture se paie en une à deux heures, les plus rares en une dizaine d'heures. Les voitures de course n'y sont pas :
le staff les ajoute s'il en veut.
"""

BASE = "Base"
CARS = [
    (BASE, [("Volkswagen Golf GTI Mk1", 7000), ("Renault 5 GT Turbo", 8000), ("Mazda MX-5 NA", 8500), ("Mini John Cooper S", 9000),
            ("Abarth 695 Biposto", 9500)]),
    ("Populaire", [("Toyota Sprinter Trueno 1600GT-Apex (AE86)", 13000), ("Alfa Romeo Junior", 14000), ("Alpine A290 Beta", 14000),
                   ("Hyundai i30 N Hatchback", 15000), ("Toyota GR86", 16000), ("Volkswagen Golf 8 GTI", 17000), ("Honda S2000 AP1", 18000),
                   ("Datsun 240Z (S30)", 18000), ("Caterham Academy", 18000), ("Alfa Romeo 75 Turbo Evoluzione", 19000),
                   ("Volkswagen Golf 8 R", 20000)]),
    ("Sport", [("Ford Escort RS Cosworth", 24000), ("Mazda RX-7 FD Spirit R", 26000), ("Lancia Delta HF integrale Evoluzione II", 28000),
               ("Audi RS 3 Sportback", 28000), ("Toyota Supra MKIV", 30000), ("BMW M2 Coupe", 30000), ("Alfa Romeo Giulia Sprint GTA", 30000),
               ("Alpine A110 S", 32000), ("Caterham 485 CSR", 32000), ("Mercedes-Benz 190E 2.5-16 Evo II", 34000),
               ("BMW M3 E30 Sport Evo (Evolution III)", 34000), ("Chevrolet Camaro ZL1", 36000), ("Lotus Emira", 38000),
               ("BMW M3 E46 CSL", 40000)]),
    ("Grand tourisme", [("Audi RS 6 Avant", 45000), ("BMW M8 Competition", 48000), ("Lotus Exige V6 Cup", 48000), ("BMW M4 CSL", 50000),
                        ("Honda NSX-R 92R", 52000), ("Porsche 911 Turbo 3.6 (964)", 55000), ("Alfa Romeo Giulia GTAm", 55000),
                        ("Porsche 718 Cayman GT4 RS", 60000), ("Audi Sport quattro", 60000), ("Audi R8 V10 performance quattro", 65000),
                        ("Peugeot 205 T16", 65000)]),
    ("Exception", [("Lamborghini Countach LP5000 QV", 80000), ("Porsche 911 GT3 RS (992)", 80000), ("Ferrari 296 GTB", 85000),
                   ("Lamborghini Huracán STO", 90000), ("Dallara Stradale", 95000), ("Ferrari 288 GTO", 110000),
                   ("Ferrari Daytona SP3", 120000)]),
]
MOD_PRICE = 25000   # voiture de mod ajoutée d'office : le staff ajuste ensuite


def mod_cars() -> list[tuple[str, str]]:
    """(modèle, nom affiché) des voitures de mods de la bibliothèque : modèle lu dans le .kspkg, nom dans le .json voisin."""
    import json
    from pathlib import Path
    from flask import current_app
    from app.services.mod_scanner import preset_car_map, prettify_name
    out = {}
    for k in sorted(Path(current_app.config["MODS_DIR"]).glob("*.kspkg")):
        try:
            cars = json.loads(k.with_suffix(".json").read_text(encoding="utf-8"))["cars"]
            names = {c["name"]: str(c["display_name"]) for c in cars}
        except (OSError, ValueError, KeyError, TypeError):
            names = {}
        for preset, model in preset_car_map(k).items():
            out.setdefault(model, names.get(preset) or prettify_name(model))
    return list(out.items())


def fill() -> int:
    """ajoute les voitures qui manquent (jeu, puis mods) ; celles déjà en place gardent le prix choisi par le staff. Renvoie le nombre d'ajouts."""
    from app.services.database import db
    from . import adapters
    from .models import RpCar
    rows = [(adapters.car_key(label), label, price, klass) for klass, cars in CARS for label, price in cars]
    rows += [(adapters.car_key(model), label, MOD_PRICE, "Mod") for model, label in mod_cars()]
    have, n = {k for (k,) in db.session.query(RpCar.key).all()}, 0
    for key, label, price, klass in rows:
        if key not in have:
            have.add(key)
            db.session.add(RpCar(key=key, label=label[:80], price=price, klass=klass))
            n += 1
    return n


def photos(cars) -> dict[int, str]:
    """{id de RpCar: adresse de sa photo} : photo du jeu (nom sans la variante), sinon image du mod ; sans photo, absente du résultat."""
    import json
    from pathlib import Path
    from flask import current_app, url_for
    from app.models import CarMeta
    from app.services.mod_scanner import get_cover_path
    from . import adapters
    urls: dict[str, str] = {}
    for m in CarMeta.query.filter(CarMeta.image_path != "", CarMeta.is_mod.isnot(True)).order_by(CarMeta.slug):
        urls.setdefault(adapters.car_key(m.display_name.rsplit(" - ", 1)[0]), url_for("serve_media", filename=m.image_path))
    # mods : nom lu dans le .json voisin, jamais dans le .kspkg (trop lourd à chaque affichage)
    for k in sorted(Path(current_app.config["MODS_DIR"]).glob("*.kspkg")):
        try:
            names = [str(c["display_name"]) for c in json.loads(k.with_suffix(".json").read_text(encoding="utf-8"))["cars"]]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if get_cover_path(k.name) is not None:
            for n in names:
                urls.setdefault(adapters.car_key(n), url_for("admin.mods_cover_view", filename=k.name))
    found = {c.id: urls.get(c.key) or urls.get(adapters.car_key(c.label)) for c in cars}
    return {i: u for i, u in found.items() if u}
