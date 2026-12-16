#!/usr/bin/env bash
# For the rehearsal of the multi-site trial on one machine (tests/test_essai_multisite.py):
# plays `ssh <target> <command>`. The "server" is the one named in the command
# (ESSAI_NOM=srvN): it gets its own root folder, its own ports, and plain processes in
# place of systemd services.
# Auteur : Aziz Mernissi
shift
nom="$(printf '%s' "$*" | sed -n 's/.*ESSAI_NOM=\([A-Za-z0-9._-]*\).*/\1/p')"
n="${nom##*[!0-9]}"
export ESSAI_RACINE="$FAUX_BASE/$nom" ESSAI_SANS_SYSTEMD=1 ESSAI_PORT=$((FAUX_PORT + 20 * n))
mkdir -p "$ESSAI_RACINE"
exec bash -c "$*"
