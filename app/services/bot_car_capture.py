#!/usr/bin/env python3
"""Fabrique data/bot_car.json (voiture du bot, AC EVO 0.10.1+) depuis une capture réseau d'un vrai joueur qui rejoint le serveur.

Le serveur 0.10.1 refuse le bot si RequestPlayerCar n'a pas les empreintes de la voiture (calculées par le jeu) :
on garde celles d'un vrai client. À refaire quand le contenu du jeu change (mise à jour) ou pour une autre voiture.

  1. capture pendant qu'un joueur se connecte :  tcpdump -i any -s 0 -w joueur.pcap "tcp port 9700"
  2. python3 -m app.services.bot_car_capture joueur.pcap data/bot_car.json [--game 0.10.1]

Seuls la voiture (car_spawn_data) et ses empreintes (car_sha_list) sont gardés : ni nom, ni Steam ID, ni mot de passe.
"""
import argparse
import json
import struct
import sys


def _varint(b, i):
    v = s = 0
    while True:
        c = b[i]
        i += 1
        v |= (c & 0x7F) << s
        if not c & 0x80:
            return v, i
        s += 7


def fields(b):
    i, out = 0, []
    while i < len(b):
        k, i = _varint(b, i)
        f, t = k >> 3, k & 7
        if t == 0:
            v, i = _varint(b, i)
        elif t == 2:
            n, i = _varint(b, i)
            v = b[i:i + n]
            i += n
        elif t == 1:
            v, i = b[i:i + 8], i + 8
        elif t == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise ValueError("type protobuf %d" % t)
        out.append((f, v))
    return out


def tcp_streams(path):
    """flux TCP client → serveur (port 9700/9701) d'un pcap (Ethernet ou Linux cooked v1/v2), réassemblés."""
    with open(path, "rb") as f:
        head = f.read(24)
        if head[:4] != b"\xd4\xc3\xb2\xa1":
            sys.exit("pcap classique attendu (tcpdump -w), pas pcapng")
        link = struct.unpack("<I", head[20:24])[0]
        skip = {1: 14, 113: 16, 276: 20}.get(link)
        if skip is None:
            sys.exit("type de lien %d non géré" % link)
        segs = {}
        while True:
            h = f.read(16)
            if len(h) < 16:
                break
            p = f.read(struct.unpack("<IIII", h)[2])
            ip = p[skip:]
            if not ip or ip[0] >> 4 != 4 or ip[9] != 6:
                continue
            ihl = (ip[0] & 15) * 4
            t = ip[ihl:struct.unpack(">H", ip[2:4])[0]]
            sp, dp, seq = struct.unpack(">HHI", t[:8])
            d = t[(t[12] >> 4) * 4:]
            if d and dp in (9700, 9701):
                segs.setdefault((ip[12:16], sp, dp), {})[seq] = d
    for segments in segs.values():
        data, nxt = b"", None
        for s in sorted(segments):
            if nxt is not None and s < nxt:
                continue
            data += segments[s]
            nxt = s + len(segments[s])
        yield data


def messages(data):
    """enveloppes [u16 longueur][02 00][u8 longueur du nom][nom][charge]."""
    i = 0
    while i + 2 <= len(data):
        n = struct.unpack("<H", data[i:i + 2])[0]
        c = data[i + 2:i + 2 + n]
        i += 2 + n
        if len(c) == n and c[:2] == b"\x02\x00":
            yield c[3:3 + c[2]].decode("ascii", "replace"), c[3 + c[2]:]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pcap")
    ap.add_argument("sortie")
    ap.add_argument("--game", default="")
    a = ap.parse_args()
    for data in tcp_streams(a.pcap):
        msgs = dict(messages(data))
        if "ClientConnectionRequest" not in msgs or "RequestPlayerCar" not in msgs:
            continue
        mech = dict(fields(msgs["ClientConnectionRequest"])).get(9, b"").decode()
        rpc = dict(fields(msgs["RequestPlayerCar"]))
        if not mech or 1 not in rpc or 4 not in rpc:
            continue
        out = {"mech": mech, "game": a.game, "car_spawn_data": rpc[1].hex(), "car_sha_list": rpc[4].hex()}
        with open(a.sortie, "w", encoding="utf-8") as f:
            json.dump(out, f)
        print("voiture %s : %d empreintes -> %s" % (mech, sum(1 for k, _ in fields(rpc[4]) if k == 1), a.sortie))
        return
    sys.exit("aucune connexion de joueur complète (ClientConnectionRequest + RequestPlayerCar) dans la capture")


if __name__ == "__main__":
    main()
