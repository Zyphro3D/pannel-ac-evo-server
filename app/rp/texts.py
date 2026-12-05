"""Textes RP envoyés au joueur (tablette, voix, Discord) : français et anglais, choisis par la langue du compte RP.

Phrases courtes, dites à voix haute par ZCoach pendant que le joueur conduit : une information par phrase.
"""

TEXTS = {
    "fr": {
        "fine_speeding": "Flashé à {speed} au lieu de {limit}. Amende de {amount} {cur}.",
        "fine_unowned": "Cette voiture n'est pas à toi. Amende de {amount} {cur}.",
        "unowned_warn": "Cette voiture n'est pas à toi. Pas de gains tant que tu la conduis.",
        "rental_over": "Location terminée : rends la voiture ou reloue-la sur la page RP.",
        "debit_fuel": "Plein de {litres} litres : {amount} {cur}.",
        "debit_repair": "Réparation : {amount} {cur}.",
        "debit_tow": "Dépannage facturé : {amount} {cur}.",
        "debit_repair_insured": "Réparation : {amount} {cur}, l'assurance paie {covered} {cur}.",
        "debit_tow_insured": "Dépannage : {amount} {cur}, l'assurance paie {covered} {cur}.",
        "mission_cancel_jump": "Mission annulée : saut de position.",
        "mission_cancel_reset": "Mission annulée : voiture remise à neuf hors du garage.",
        "mission_offer_delivery": "Livraison disponible : de {from} à {to}, {reward} {cur}.",
        "mission_offer_taxi": "Course de taxi : client à {from}, direction {to}.",
        "mission_start_delivery": "Colis chargé. Direction {to}, tu as {minutes} minutes.",
        "mission_start_taxi": "Client à bord. Direction {to}.",
        "mission_done": "Mission réussie : {amount} {cur}.",
        "mission_late": "Trop tard. Mission ratée.",
        "mission_capped": "Plafond de gains atteint pour cette heure.",
        "payment_in": "Paiement reçu de {who} : {amount} {cur}.",
        "low_balance": "Solde insuffisant.",
        "licence_suspended": "Permis suspendu : plus de points. Plus de missions tant qu'il n'est pas rendu.",
        "debit_toll": "Péage {place} : {amount} {cur}.",
        "stamp": "Tampon : {place}. {count} sur {total}.",
        "passport_done": "Passeport complet ! Bonus de {amount} {cur}.",
        "fine_police": "Amende de la police, {officer} : {amount} {cur}. Motif : {why}.",
        "police_issued": "Amende donnée à {who} : {amount} {cur}.",
        "chase_start": "Police ! {officer} te demande de t'arrêter.",
        "chase_started": "Poursuite lancée contre {who}.",
        "chase_arrest": "Arrêté par {officer}. Amende de {amount} {cur}.",
        "chase_arrested": "{who} est arrêté.",
        "chase_escape": "Tu as semé la police.",
        "chase_escaped": "{who} t'a semé.",
        "chase_flee": "Délit de fuite : {amount} {cur} d'amende et {points} points retirés.",
        "chase_fled": "{who} a pris la fuite : délit de fuite constaté.",
        "chase_dropped": "{officer} a abandonné la poursuite.",
        "chase_dropped_self": "Poursuite de {who} abandonnée.",
    },
    "en": {
        "fine_speeding": "Caught at {speed} in a {limit} zone. Fine: {amount} {cur}.",
        "fine_unowned": "This car isn't yours. Fine: {amount} {cur}.",
        "unowned_warn": "This car isn't yours. No earnings while you drive it.",
        "rental_over": "Rental over: return the car or rent it again on the RP page.",
        "debit_fuel": "{litres} litres of fuel: {amount} {cur}.",
        "debit_repair": "Repair: {amount} {cur}.",
        "debit_tow": "Tow truck charged: {amount} {cur}.",
        "debit_repair_insured": "Repair: {amount} {cur}, insurance pays {covered} {cur}.",
        "debit_tow_insured": "Tow truck: {amount} {cur}, insurance pays {covered} {cur}.",
        "mission_cancel_jump": "Mission cancelled: position jump.",
        "mission_cancel_reset": "Mission cancelled: car reset outside a garage.",
        "mission_offer_delivery": "Delivery available: {from} to {to}, {reward} {cur}.",
        "mission_offer_taxi": "Taxi ride: customer at {from}, going to {to}.",
        "mission_start_delivery": "Parcel loaded. Head to {to}, you have {minutes} minutes.",
        "mission_start_taxi": "Customer on board. Head to {to}.",
        "mission_done": "Mission complete: {amount} {cur}.",
        "mission_late": "Too late. Mission failed.",
        "mission_capped": "Earnings cap reached for this hour.",
        "payment_in": "Payment from {who}: {amount} {cur}.",
        "low_balance": "Not enough money.",
        "licence_suspended": "Licence suspended: no points left. No missions until it is restored.",
        "debit_toll": "{place} toll: {amount} {cur}.",
        "stamp": "Stamp: {place}. {count} of {total}.",
        "passport_done": "Passport complete! Bonus: {amount} {cur}.",
        "fine_police": "Police fine from {officer}: {amount} {cur}. Reason: {why}.",
        "police_issued": "Fine given to {who}: {amount} {cur}.",
        "chase_start": "Police! {officer} is asking you to pull over.",
        "chase_started": "Chase started against {who}.",
        "chase_arrest": "Arrested by {officer}. Fine: {amount} {cur}.",
        "chase_arrested": "{who} is under arrest.",
        "chase_escape": "You lost the police.",
        "chase_escaped": "{who} got away.",
        "chase_flee": "Hit and run: {amount} {cur} fine and {points} points removed.",
        "chase_fled": "{who} fled: hit and run recorded.",
        "chase_dropped": "{officer} gave up the chase.",
        "chase_dropped_self": "Chase of {who} dropped.",
    },
}


def render(key: str, lang: str = "fr", **params) -> str:
    table = TEXTS.get(lang) or TEXTS["fr"]
    text = table.get(key) or TEXTS["fr"].get(key) or key
    try:
        return text.format(**params)
    except (KeyError, IndexError):
        return text
