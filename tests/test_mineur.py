"""Public gateway and the light miner for everyone (regam mineur).
Author: Aziz Mernissi."""
import json
import os
import re
import urllib.request

from regam.crypto import format_address
from regam.transaction import transfer
from regam.__main__ import _load_key

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401


def post_raw(port, path, body, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body,
                                 headers=headers or {}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


def test_public_gateway_and_miner_for_everyone(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "200",
          "--epoch-blocks", "40", "--puzzle-bits", "2")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    status = lambda port: json.loads(get(port, "/status")[2])
    wait_for(lambda: status(base + 1)["height"] >= 3, timeout=60)

    # the gateway: an observer without key, next to node 1, open to transactions
    gw = str(tmp_path / "public")
    out = regam("passerelle", "--from", os.path.join(net, "node1"), "--home", gw,
                "--p2p-port", str(base + 8), "--rpc-port", str(base + 9)).stdout
    assert "Passerelle publique créée" in out
    cfg = json.load(open(os.path.join(gw, "config.json")))
    assert cfg["public_gateway"] and not os.path.exists(os.path.join(gw, "key.json"))
    start_node(procs, gw)
    rpc = base + 9
    wait_for(lambda: status(rpc)["height"] >= status(base + 1)["height"] - 2, timeout=60)
    assert not status(rpc)["is_validator"]

    # a browser wallet may call it from another site
    code, headers, _ = post_raw(rpc, "/tx", b"", {"Origin": "https://wallet.example"})
    assert headers.get("Access-Control-Allow-Origin") == "*"
    req = urllib.request.Request(f"http://127.0.0.1:{rpc}/status", method="OPTIONS")
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200 and "POST" in resp.headers["Access-Control-Allow-Methods"]

    # the miner for everyone: creates its key, waits for coins, locks the deposit, mines
    key = str(tmp_path / "home" / ".regam" / "mineur.json")
    gw_url = f"http://127.0.0.1:{rpc}"
    out = regam("mineur", "--rpc", gw_url, "--key", key, "--une-fois", check=False)
    assert out.returncode != 0 and "Nouvelle clé de mineur créée" in out.stdout
    assert "il faut 1 000 RGC en dépôt" in out.stdout
    assert oct(os.stat(key).st_mode & 0o777) == "0o600"
    address = re.search(r"Adresse du mineur : (\S+)", out.stdout).group(1)
    assert address == format_address(_load_key(key).address)

    regam("send", "--rpc", gw_url, "--key", os.path.join(net, "faucet.json"),
          "--to", address, "--amount", "1001")
    wait_for(lambda: int(json.loads(get(rpc, f"/account/{address}")[2])["balance"]) > 0,
             timeout=60)
    out = regam("mineur", "--rpc", gw_url, "--key", key, "--depot-auto", "--une-fois").stdout
    assert "dépôt de 1 000 RGC envoyé" in out and "ticket envoyé" in out
    acc = lambda: json.loads(get(rpc, f"/account/{address}")[2])
    wait_for(lambda: acc()["has_ticket"] and int(acc()["deposit"]) == 1000 * 10**9, timeout=60)
    hist = json.loads(get(rpc, f"/history/{address}")[2])["txs"]
    assert [t["kind"] for t in hist] == [4, 2, 1]          # ticket, deposit, coins received
    assert not hist[2]["outgoing"] and hist[1]["outgoing"]
    # a second run in the same epoch sends nothing twice
    out = regam("mineur", "--rpc", gw_url, "--key", key, "--une-fois").stdout
    assert "déjà son ticket" in out

    # forged signatures: refused, then the client is banned
    kp = _load_key(os.path.join(net, "faucet.json"))
    info = json.loads(get(rpc, f"/mining/{format_address(kp.address)}")[2])
    tx = transfer(kp, kp.address, 1, info["pending_nonce"], int(info["fee"]), info["chain_id"])
    raw = bytearray(tx.encode())
    raw[-5] ^= 1                              # breaks the signature
    body = json.dumps({"tx": raw.hex()}).encode()
    # as Caddy forwards it: the client is the address it saw
    via = {"X-Forwarded-For": "185.10.20.7"}
    answers = [post_raw(rpc, "/tx", body, via) for _ in range(4)]
    assert answers[0][0] == 400 and "signature" in answers[0][2]
    assert answers[3][0] == 429               # banned after three forged signatures
    assert get(rpc, "/status")[0] == 200      # other clients are still served


def test_the_miner_tries_itself_without_a_network(capsys, monkeypatch):
    """`regam mineur --essai`, and the built files with REGAM_MINEUR_ESSAI=1: a ticket of
    each form at the size of the mainnet, given to the rules of a node. It says so, and it
    says it failed when a ticket is refused."""
    import pytest

    import regam.__main__ as cli
    from regam import polw

    cli.essai_mineur()
    out = capsys.readouterr().out
    assert out.count("accepté") == 3 and "version 1 (scrypt)" in out and "époque suivante" in out
    assert out.rstrip().endswith("ESSAI RÉUSSI : ce mineur sait faire les deux formes de ticket")

    # a miner whose second-form proof is wrong must not say it works
    good = polw.make_proof

    def spoiled(params, version, *rest, **more):
        proof = good(params, version, *rest, **more)
        return proof if version < 2 else proof[:8] + bytes(len(proof) - 8)
    monkeypatch.setattr(polw, "make_proof", spoiled)
    with pytest.raises(SystemExit, match="ESSAI ÉCHOUÉ"):
        cli.essai_mineur()
    assert "ESSAI RÉUSSI" not in capsys.readouterr().out


def _https_node(tmp_path):
    """A node answering /status over HTTPS, with a certificate for the name localhost
    signed by an authority made for this test: (server, address, the authority's file)."""
    import datetime
    import http.server
    import ssl
    import threading

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    def certificate(name, key, issuer, issuer_key, authority):
        now = datetime.datetime.now(datetime.timezone.utc)
        builder = (x509.CertificateBuilder()
                   .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
                   .issuer_name(issuer).public_key(key.public_key())
                   .serial_number(x509.random_serial_number())
                   .not_valid_before(now - datetime.timedelta(minutes=5))
                   .not_valid_after(now + datetime.timedelta(hours=1))
                   .add_extension(x509.BasicConstraints(ca=authority, path_length=None), critical=True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
                                  critical=False)
                   .add_extension(x509.KeyUsage(
                       digital_signature=not authority, key_cert_sign=authority, crl_sign=authority,
                       content_commitment=False, key_encipherment=False, data_encipherment=False,
                       key_agreement=False, encipher_only=False, decipher_only=False), critical=True))
        if not authority:
            builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]),
                                            critical=False)
        return builder.sign(issuer_key, hashes.SHA256())

    pem = serialization.Encoding.PEM
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "autorité d'essai REGAM")])
    ca = certificate("autorité d'essai REGAM", ca_key, ca_name, ca_key, True)
    leaf = certificate("localhost", key, ca.subject, ca_key, False)
    (tmp_path / "autorite.pem").write_bytes(ca.public_bytes(pem))
    (tmp_path / "noeud.pem").write_bytes(leaf.public_bytes(pem) + key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))

    class Status(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"height": 7}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Status)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "noeud.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"https://localhost:{server.server_address[1]}", str(tmp_path / "autorite.pem")


def test_the_miner_finds_the_authorities_of_the_system_and_never_stops_checking(tmp_path, monkeypatch, capsys):
    """The miner built for Mac refused every HTTPS node (15 December 2026): Python looked
    for the certificate authorities where the computer that built it kept them. The miner
    now reads the files a system keeps them in. A node whose authority is in none of them
    is still refused: the check itself is never taken off."""
    import pytest

    import regam.__main__ as cli

    server, url, authority = _https_node(tmp_path)
    try:
        # the authority is in none of the lists: refused, by the miner and by its network essai
        monkeypatch.setattr(cli, "_CA_FILES", ())
        monkeypatch.setattr(cli, "_TLS", None)
        with pytest.raises(cli._Unreachable, match="CERTIFICATE_VERIFY_FAILED"):
            cli._try_rpc(url, "/status")
        with pytest.raises(SystemExit, match="ESSAI RÉSEAU ÉCHOUÉ"):
            cli.essai_reseau(url)
        assert "RÉUSSI" not in capsys.readouterr().out

        # the authority is in a file of the system: the node is reached, even with nothing
        # but what the miner brings (defaults=False: a Mac that did not build the file)
        monkeypatch.setattr(cli, "_CA_FILES", (str(tmp_path / "absent.pem"), authority))
        monkeypatch.setattr(cli, "_TLS", None)
        assert cli._try_rpc(url, "/status") == {"height": 7}
        assert cli._rpc(url, "/status") == {"height": 7}
        cli.essai_reseau(url)
        out = capsys.readouterr().out
        assert out.count("bloc 7") == 2 and "avec ses propres certificats" in out
        assert out.rstrip().endswith("ESSAI RÉSEAU RÉUSSI : ce mineur sait joindre le nœud")

        # the right authority, the wrong name: refused too
        monkeypatch.setattr(cli, "_TLS", None)
        with pytest.raises(cli._Unreachable, match="CERTIFICATE_VERIFY_FAILED"):
            cli._try_rpc(url.replace("localhost", "127.0.0.1"), "/status")
        for context in (cli._tls(), cli._tls(defaults=False)):
            assert context.check_hostname and context.verify_mode.name == "CERT_REQUIRED"
    finally:
        server.shutdown()
