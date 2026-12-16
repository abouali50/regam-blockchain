#!/usr/bin/env bash
# For the systemd rehearsal of the multi-site trial (repetition.sh): plays
# `ssh root@172.30.0.1N <command>` with `docker exec` into the machine essai-1N.
# Auteur : Aziz Mernissi
while [ "${1:-}" != "${1#-}" ]; do case "$1" in -o) shift 2 ;; *) shift ;; esac; done
cible="$1"; shift
adresse="${cible#*@}"
exec docker exec -i "essai-${adresse##*.}" bash -c "$*"
