#!/usr/bin/env python3
"""Où passent les votes d'un nœud Rust (v1, étape 6).

  python3 deploy/lire-mesure-rust.py <mesure.tsv> [--depuis <bloc>] [--jusqu-a <bloc>]

Lit le fichier que `regam-noeud valide --mesure <fichier>` écrit, une ligne par bloc rendu
final, et dit en quelques lignes : quand ses votes partent, combien de votes des autres
étaient déjà là, le temps passé sur le disque, et ce qui a attendu entre les fils du nœud.

Tous les temps du fichier sont en microsecondes, comptés depuis la proposition du bloc :
son arrivée chez ce nœud, ou son départ quand c'est lui qui propose. Le temps entre une
proposition reçue et le vote de ce nœud est partagé en trois : l'attente avant que la
boucle du nœud la prenne, le disque, et le reste, qui est du calcul. Son engagement, lui,
est compté depuis ce qu'il attendait en dernier : son propre vote, ou le dernier vote des
autres qu'il lui fallait. Les engagements des autres sont comptés depuis le même instant :
on voit qui s'engage le plus vite, sur une seule horloge. Les blocs rendus
finals à un autre tour que le premier sont comptés à part : leurs temps sont ceux des
délais, pas ceux du nœud. Les blocs où ce nœud n'a pas donné ses deux votes (il ne
votait pas encore, ou le bloc était final avant) sont comptés à part eux aussi.

Cet outil ne lit que ce fichier. Il ne touche à aucun nœud. Auteur : Aziz Mernissi.
"""
import sys

COLUMNS = ("bloc tour propose proposition_attente vote vote_disque votes_recus_avant "
           "engagement_declencheur engagement_attente engagement engagement_disque "
           "engagements_recus_avant final attente_reception_max attente_reception_somme "
           "attente_reception_nombre attente_envoi_max attente_envoi_somme attente_envoi_nombre "
           "votes_recus engagements_recus").split()


def read(path):
    """The lines of the file, as dictionaries of numbers (None where the node noted nothing)."""
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            cells = line.rstrip("\n").split("\t")
            if len(cells) != len(COLUMNS) or cells[0] == COLUMNS[0]:
                continue                      # the header, or a line cut by a stop
            try:
                row = {name: (int(cell) if cell else None) for name, cell in zip(COLUMNS[:-2], cells)}
                for name, cell in zip(COLUMNS[-2:], cells[-2:]):
                    row[name] = [int(x) for x in cell.split(",")] if cell else []
            except ValueError:
                continue
            if row["bloc"] is not None and row["tour"] is not None:
                rows.append(row)
    return rows


def quantile(values, q):
    """The value below which a share `q` of the values lies (None without values)."""
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))] if values else None


def ms(value):
    return "?" if value is None else f"{value / 1000:.2f}".replace(".", ",")


def shares(counts, total):
    return ", ".join(f"{n} : {100 * count / total:.0f} %" for n, count in sorted(counts.items()))


def summary(rows):
    """The lines to print for these blocks."""
    out = []
    if not rows:
        return ["mesure : aucun bloc lu"]
    first = [r for r in rows if r["tour"] == 0]
    voted = [r for r in first if r["vote"] is not None and r["engagement"] is not None]
    out.append(f"mesure : {len(rows)} blocs, du bloc {rows[0]['bloc']} au bloc {rows[-1]['bloc']} ; "
               f"{sum(1 for r in rows if r['propose'])} proposés par ce nœud ; "
               f"{len(rows) - len(first)} rendus finals après le premier tour et "
               f"{len(first) - len(voted)} sans ses deux votes (comptés à part)")
    if not voted:
        return out + ["mesure : ce nœud n'a voté dans aucun de ces blocs"]
    others = [r for r in voted if not r["propose"]]
    for name, field, label in (("vote", "votes_recus_avant", "votes"), ("engagement", "engagements_recus_avant", "engagements")):
        counts = {}
        for r in voted:
            counts[r[field]] = counts.get(r[field], 0) + 1
        out.append(f"quand son {name} part, {label} des autres déjà reçus : {shares(counts, len(voted))}")
    out.append("depuis la proposition, la moitié du temps en moins de (ms) : "
               f"son vote {ms(quantile([r['vote'] for r in others or voted], 0.5))}, "
               f"son engagement {ms(quantile([r['engagement'] for r in others or voted], 0.5))}, "
               f"le bloc final {ms(quantile([r['final'] for r in others or voted], 0.5))}"
               + ("" if others else " (blocs qu'il propose)"))
    parts = [(r["proposition_attente"], r["vote"] - r["proposition_attente"] - r["vote_disque"], r["vote_disque"])
             for r in others if r["proposition_attente"] is not None and r["vote_disque"] is not None]
    if parts:
        out.append("de la proposition à son vote, la moitié du temps en moins de (ms) : "
                   f"attente avant la boucle du nœud {ms(quantile([p[0] for p in parts], 0.5))}, "
                   f"calcul (vérifier, exécuter le bloc, signer) {ms(quantile([p[1] for p in parts], 0.5))}, "
                   f"disque {ms(quantile([p[2] for p in parts], 0.5))}")
    # What its commitment waited for last: its own vote leaving, or the last vote of the
    # others it needed. From there, its commitment and those of the others are on one clock.
    led = [r for r in voted if r["engagement_declencheur"] is not None and r["engagement_attente"] is not None
           and r["engagement_disque"] is not None]
    if led:
        took = [r["engagement"] - r["engagement_declencheur"] for r in led]
        out.append("du dernier vote attendu à son engagement, la moitié du temps en moins de (ms) : "
                   f"attente avant la boucle du nœud {ms(quantile([r['engagement_attente'] for r in led], 0.5))}, "
                   "calcul (vérifier les votes, signer) "
                   f"{ms(quantile([t - r['engagement_attente'] - r['engagement_disque'] for t, r in zip(took, led)], 0.5))}, "
                   f"disque {ms(quantile([r['engagement_disque'] for r in led], 0.5))}")
        most = max(len(r["engagements_recus"]) for r in led)
        ranks = [ms(quantile([r["engagements_recus"][i] - r["engagement_declencheur"] for r in led
                              if len(r["engagements_recus"]) > i], 0.5)) for i in range(most)]
        out.append("après ce dernier vote (ms, la moitié du temps en moins de) : "
                   f"son engagement part {ms(quantile(took, 0.5))} plus tard ; ceux des autres arrivent "
                   + (", ".join(ranks) + " plus tard" if ranks else "trop tard pour être notés"))
    for label, field in (("votes", "votes_recus"), ("engagements", "engagements_recus")):
        most = max((len(r[field]) for r in others or voted), default=0)
        ranks = [ms(quantile([r[field][i] for r in others or voted if len(r[field]) > i], 0.5)) for i in range(most)]
        out.append(f"arrivée des {label} des autres, du premier au dernier (ms, la moitié du temps en moins de) : "
                   + (", ".join(ranks) if ranks else "aucun"))
    out.append("écriture sur le disque avant de signer (ms) : "
               f"pour le vote {ms(quantile([r['vote_disque'] for r in voted], 0.5))} la moitié du temps, "
               f"{ms(quantile([r['vote_disque'] for r in voted], 0.9))} neuf fois sur dix ; "
               f"pour l'engagement {ms(quantile([r['engagement_disque'] for r in voted], 0.5))} et "
               f"{ms(quantile([r['engagement_disque'] for r in voted], 0.9))}")
    for label, prefix in (("entre le fil qui écoute et la boucle du nœud", "attente_reception"),
                          ("entre la boucle du nœud et le fil qui envoie", "attente_envoi")):
        kept = [r for r in voted if r[prefix + "_nombre"]]
        means = [r[prefix + "_somme"] / r[prefix + "_nombre"] for r in kept]
        worst = [r[prefix + "_max"] for r in kept]
        out.append(f"attente {label} (ms) : en moyenne {ms(quantile(means, 0.5))} la moitié du temps ; "
                   f"la pire d'un bloc, {ms(quantile(worst, 0.5))} la moitié du temps, "
                   f"{ms(quantile(worst, 0.9))} neuf fois sur dix, {ms(max(worst, default=None))} au plus")
    return out


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    low, high = 0, None
    rest = argv[1:]
    while rest:
        if len(rest) < 2 or rest[0] not in ("--depuis", "--jusqu-a") or not rest[1].isdigit():
            print("usage : lire-mesure-rust.py <mesure.tsv> [--depuis <bloc>] [--jusqu-a <bloc>]")
            return 2
        if rest[0] == "--depuis":
            low = int(rest[1])
        else:
            high = int(rest[1])
        rest = rest[2:]
    try:
        rows = read(argv[0])
    except OSError as e:
        print(f"mesure : {argv[0]} ne se lit pas ({e})")
        return 1
    rows = [r for r in rows if r["bloc"] >= low and (high is None or r["bloc"] <= high)]
    for line in summary(rows):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
