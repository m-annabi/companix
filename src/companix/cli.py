"""Ligne de commande : installation, diagnostic, traitement d'un fichier, serveur web."""

from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import logging.handlers
import shutil
import socket
import sys
import time
from pathlib import Path

from companix import __version__
from companix.config import (
    Config,
    default_home,
    load_config,
    normalize_host,
    normalize_team_domain,
    update_config_file,
    write_default_config,
)

OK, WARN, FAIL = "[ OK ]", "[ !! ]", "[ERREUR]"


def _say(text: str = "") -> None:
    print(text, flush=True)


def _setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _setup_logging(config: Config, *, to_file: bool) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s : %(message)s", "%Y-%m-%d %H:%M:%S")
    has_console = sys.stderr is not None
    if to_file:
        config.logs_dir.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = logging.handlers.RotatingFileHandler(
            config.logs_dir / "companix.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8-sig"
        )  # avec BOM : Windows PowerShell 5.1 et les vieux éditeurs lisent alors les accents correctement
        handler.setFormatter(formatter)
        root.addHandler(handler)
        if not has_console:
            # Lancé sans console (pythonw, tâche planifiée) : les bibliothèques qui écrivent sur la
            # sortie standard trouvent un fichier plutôt que rien.
            stream = open(config.logs_dir / "console.log", "a", buffering=1, encoding="utf-8-sig")  # noqa: SIM115
            sys.stdout = sys.stderr = stream
    if has_console:
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        root.addHandler(console)


def _config(args: argparse.Namespace) -> Config:
    return load_config(args.home)


# ------------------------------------------------------------------------------------------------
# init
# ------------------------------------------------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> int:
    home = Path(args.home).expanduser() if args.home else default_home()
    config_path = home / "config.toml"
    if config_path.exists() and not args.force:
        _say(f"{OK} Configuration déjà présente : {config_path}")
        load_config(home).ensure_dirs()
        return 0
    names = list(args.societe or [])
    emails = list(args.email or [])
    interactive = sys.stdin is not None and sys.stdin.isatty() and not args.yes
    if interactive and not names:
        answer = input("Raison sociale telle qu'elle figure sur vos courriers (vide pour passer) : ").strip()
        if answer:
            names.append(answer)
    if interactive and not emails:
        answer = input(
            "Votre adresse e-mail, pour l'accès distant par Cloudflare (vide pour passer) : "
        ).strip()
        if answer:
            emails.append(answer)
    write_default_config(home, emails=emails, recipient_names=names, overwrite=args.force)
    load_config(home).ensure_dirs()
    _say(f"{OK} Dossier de données : {home}")
    _say(f"{OK} Configuration écrite : {config_path}")
    _say("Suite : `companix doctor`, puis `companix serve`.")
    return 0


# ------------------------------------------------------------------------------------------------
# doctor
# ------------------------------------------------------------------------------------------------


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host if host != "localhost" else "127.0.0.1", port)) == 0


def _loopback_resolution(host: str) -> tuple[bool, str]:
    """Le nom désigne-t-il ce PC ? Le tunnel résout le nom privé ici, avec le résolveur de Windows."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False, "nom introuvable sur ce PC"
    addresses = sorted({str(info[4][0]) for info in infos})
    try:
        loopback = bool(addresses) and all(
            ipaddress.ip_address(a.split("%")[0]).is_loopback for a in addresses
        )
    except ValueError:
        loopback = False
    return loopback, ", ".join(addresses) or "aucune adresse"


def _try_model(client) -> int:
    """Trois essais réels du modèle : texte, lecture d'une image, réponse structurée. Rend le nombre d'échecs."""
    from PIL import Image, ImageDraw, ImageFont

    from companix import prompts
    from companix.imaging import to_jpeg
    from companix.llm import LlmError
    from companix.models import ArbitrageDecoupage

    try:
        started = time.monotonic()
        answer = client.chat_text(
            "Réponds en un mot.", "Quelle est la capitale de la Suisse ?", num_predict=20
        )
        _say(f"{OK} Réponse du modèle en {time.monotonic() - started:.1f} s : {answer[:60]!r}")

        image = Image.new("RGB", (900, 260), "white")
        try:
            font = ImageFont.load_default(size=64)
        except TypeError:  # Pillow sans police vectorielle intégrée
            font = ImageFont.load_default()
        ImageDraw.Draw(image).text((40, 80), "FACTURE 4821", fill="black", font=font)
        started = time.monotonic()
        seen = client.chat_text(
            prompts.TRANSCRIPTION_SYSTEM, prompts.TRANSCRIPTION_USER, images=[to_jpeg(image)], num_predict=60
        )
        marker = OK if "4821" in seen else WARN
        _say(
            f"{marker} Lecture d'une image en {time.monotonic() - started:.1f} s : {seen[:60]!r} (attendu : FACTURE 4821)"
        )

        verdict = client.chat_json(
            prompts.ARBITER_SYSTEM,
            prompts.arbiter_user(
                "Nous vous adressons nos salutations distinguées.\nAlpha SA",
                "Beta AG\nZürich, 3. Dezember 2026\nBetreff: Offerte\nSehr geehrte Damen und Herren",
            ),
            ArbitrageDecoupage,
            num_predict=200,
        )
        marker = OK if verdict.nouveau_courrier else WARN
        _say(f"{marker} Réponse structurée : nouveau courrier = {verdict.nouveau_courrier} (attendu : True)")

        for item in client._request("GET", "/api/ps", timeout=5).get("models", []):  # noqa: SLF001
            size, vram = item.get("size", 0), item.get("size_vram", 0)
            share = round(100 * vram / size) if size else 0
            _say(f"{OK if share >= 99 else WARN} {item.get('name')} : {share} % en mémoire GPU.")
    except LlmError as exc:
        _say(f"{FAIL} Le modèle ne répond pas : {exc}")
        return 1
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from companix import qr
    from companix.llm import OllamaClient
    from companix.ocr import TextReader

    failures = 0
    config = _config(args)
    _say(f"companix {__version__}, Python {sys.version.split()[0]}, données : {config.home}")

    if not config.config_path.exists():
        _say(f"{WARN} Pas de config.toml : valeurs par défaut (lancer `companix init`).")
    problems = config.problems()
    for problem in problems:
        _say(f"{FAIL} Configuration : {problem}")
    failures += len(problems)

    try:
        config.ensure_dirs()
        probe = config.tmp_dir / "ecriture.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        _say(f"{OK} Dossier de données accessible en écriture.")
    except OSError as exc:
        _say(f"{FAIL} Dossier de données inutilisable : {exc}")
        failures += 1

    try:
        import pypdfium2  # noqa: F401

        _say(f"{OK} Lecture des PDF (PDFium).")
    except ImportError as exc:
        _say(f"{FAIL} pypdfium2 manquant : {exc}")
        failures += 1

    decoders = qr.available_decoders()
    if "zxing-cpp" in decoders:
        _say(f"{OK} Codes QR : {', '.join(decoders)}.")
    else:
        _say(
            f"{WARN} Codes QR : OpenCV seul. `pip install zxing-cpp` rend la lecture plus robuste sur les scans médiocres."
        )

    client = OllamaClient(config.ollama)
    status = client.status()
    if not config.ollama.enabled:
        _say(f"{WARN} Modèle local désactivé (ollama.enabled = false) : ni résumé ni lecture des scans.")
    elif status["reachable"] and status["model_present"]:
        _say(f"{OK} Ollama {status['version']} joignable, modèle {status['model']} installé.")
        if args.essai:
            failures += _try_model(client)
    else:
        _say(f"{WARN} Modèle local indisponible : {status['error']}")
        _say("       Le découpage et les QR-factures fonctionnent quand même ; les fiches attendront.")

    reader = TextReader(config.ocr, client)
    tess_ok, tess_detail = reader.tesseract_status()
    if tess_ok:
        _say(f"{OK} Tesseract (OCR de secours) : {tess_detail}.")
    else:
        _say(f"{WARN} Tesseract absent ({tess_detail}) : facultatif, utile si Ollama est arrêté.")

    if config.recipient.names:
        _say(f"{OK} Destinataire : {', '.join(config.recipient.names)}.")
    else:
        _say(
            f"{WARN} Destinataire non renseigné ([recipient] names) : le découpage perd son meilleur indice."
        )

    server = config.server
    if server.auth_mode == "cloudflare" and not problems:
        from companix.web.auth import fetch_jwks

        try:
            keys = fetch_jwks(config.cf_certs_url).get("keys", [])
            _say(
                f"{OK} Cloudflare Access : {len(keys)} clé(s) publique(s) pour {server.cf_team_domain}, hôte {server.public_host}."
            )
        except Exception as exc:  # noqa: BLE001 - diagnostic : toute erreur est affichée
            _say(f"{FAIL} Cloudflare Access : clés injoignables sur {config.cf_certs_url} ({exc}).")
            failures += 1
    elif server.auth_mode == "prive" and not problems:
        _say(
            f"{OK} Accès par le réseau privé Cloudflare : http://{server.private_host}:{server.port} "
            "(appareils inscrits, application Cloudflare One)."
        )
        points_here, detail = _loopback_resolution(server.private_host)
        if points_here:
            _say(f"{OK} {server.private_host} désigne bien ce PC ({detail}).")
        else:
            _say(
                f"{WARN} {server.private_host} ne désigne pas ce PC ({detail}) : le tunnel ne trouvera pas "
                "companix. Lancer scripts\\hosts.ps1 (droits d'administrateur)."
            )
    elif server.auth_mode == "local":
        _say(
            f"{OK} Accès local seulement (http://127.0.0.1:{server.port}). Accès distant : docs/cloudflare.md."
        )

    if shutil.which("cloudflared"):
        _say(f"{OK} cloudflared installé.")
    else:
        _say(f"{WARN} cloudflared introuvable dans le PATH (nécessaire pour l'accès distant).")

    if _port_in_use(server.host, server.port):
        _say(f"{WARN} Le port {server.port} est occupé : companix tourne peut-être déjà.")
    else:
        _say(f"{OK} Port {server.port} libre.")

    _say()
    _say("Tout est prêt." if failures == 0 else f"{failures} point(s) bloquant(s) à corriger.")
    return 0 if failures == 0 else 1


# ------------------------------------------------------------------------------------------------
# serve
# ------------------------------------------------------------------------------------------------


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from companix.web.app import create_app

    config = _config(args)
    if args.port:
        config.server.port = args.port
    problems = config.problems()
    if problems:
        for problem in problems:
            _say(f"{FAIL} {problem}")
        return 2
    _setup_logging(config, to_file=True)
    log = logging.getLogger("companix")
    app = create_app(config)
    mode = config.server.auth_mode
    log.info("companix %s, données %s, accès %s", __version__, config.home, mode)
    if mode == "local":
        _say(f"companix écoute sur http://127.0.0.1:{config.server.port} (accès local seulement).")
    else:
        _say(
            f"companix écoute sur 127.0.0.1:{config.server.port}, accès par https://{config.server.public_host} (Cloudflare Access)."
        )
    uvicorn.run(
        app,
        host=config.server.host,
        port=config.server.port,
        log_config=None,
        server_header=False,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
    )
    return 0


# ------------------------------------------------------------------------------------------------
# process / list / reanalyze
# ------------------------------------------------------------------------------------------------


def _open(args: argparse.Namespace):
    from companix.db import Database
    from companix.pipeline import Pipeline

    config = _config(args)
    config.ensure_dirs()
    db = Database(config.db_path)
    return config, db, Pipeline(config, db)


def _print_batch(db, batch_id: int) -> None:
    from companix.analysis import format_amount
    from companix.db import loads

    batch = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    _say(
        f"Lot {batch_id} : {batch['filename']}, {batch['page_count']} pages, état {batch['status']}{' : ' + batch['error'] if batch['error'] else ''}"
    )
    for row in db.all("SELECT * FROM letters WHERE batch_id = ? ORDER BY ordinal", (batch_id,)):
        pages = loads(row["page_indexes"], [])
        span = f"p. {pages[0] + 1}" if len(pages) == 1 else f"p. {pages[0] + 1}-{pages[-1] + 1}"
        amount = format_amount(row["amount"], row["currency"]) if row["amount"] else ""
        due = f" échéance {row['due_date']}" if row["due_date"] else ""
        check = " [découpage à vérifier]" if row["review"] == "a_verifier" else ""
        _say(
            f"  {row['ordinal']:>2}. {span:<10} {row['doc_type'] or '?':<18} {row['sender'] or '(expéditeur inconnu)'}  {amount}{due}{check}"
        )
        if row["summary"]:
            _say(f"      {row['summary']}")
        for d in db.all("SELECT * FROM deadlines WHERE letter_id = ? ORDER BY due_date", (row["id"],)):
            _say(f"      délai {d['due_date']} : {d['description']}")
        flags = loads(row["flags"], [])
        if flags:
            _say(f"      à contrôler : {', '.join(flags)}")


def cmd_process(args: argparse.Namespace) -> int:
    from companix.pdfio import PdfError

    config, db, pipeline = _open(args)
    if args.sans_modele:
        config.ollama.enabled = False
    _setup_logging(config, to_file=False)
    logging.getLogger().setLevel(logging.WARNING)
    code = 0
    for name in args.fichiers:
        path = Path(name).expanduser()
        if not path.is_file():
            _say(f"{FAIL} Fichier introuvable : {path}")
            code = 1
            continue
        try:
            batch_id = pipeline.process_file(path)
        except PdfError as exc:
            _say(f"{FAIL} {path.name} : {exc}")
            code = 1
            continue
        if args.json:
            from companix.web.app import letter_json

            rows = db.all("SELECT * FROM letters WHERE batch_id = ? ORDER BY ordinal", (batch_id,))
            _say(
                json.dumps(
                    {"lot": batch_id, "courriers": [letter_json(r) for r in rows]},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            _print_batch(db, batch_id)
    return code


def cmd_list(args: argparse.Namespace) -> int:
    _, db, _ = _open(args)
    rows = db.all("SELECT * FROM batches ORDER BY id DESC LIMIT 50")
    if not rows:
        _say("Aucun lot.")
    for row in rows:
        letters = db.scalar("SELECT COUNT(*) FROM letters WHERE batch_id = ?", (row["id"],))
        _say(
            f"{row['id']:>4}  {row['received_at'][:10]}  {row['status']:<8}  {row['page_count']:>3} p.  {letters:>3} courriers  {row['filename']}"
        )
    return 0


def cmd_reanalyze(args: argparse.Namespace) -> int:
    config, db, pipeline = _open(args)
    _setup_logging(config, to_file=False)
    count = pipeline.queue_analysis(batch_id=args.lot, only_missing=not args.tout)
    _say(f"{count} courrier(s) remis en file.")
    if count:
        pipeline.drain()
        ok = db.scalar("SELECT COUNT(*) FROM letters WHERE analysis_status = 'ok'")
        total = db.scalar("SELECT COUNT(*) FROM letters")
        _say(f"{ok} fiche(s) rédigée(s) sur {total} courrier(s).")
    return 0


# ------------------------------------------------------------------------------------------------
# golden
# ------------------------------------------------------------------------------------------------


def cmd_golden(args: argparse.Namespace) -> int:
    from companix import golden

    config, db, _ = _open(args)
    if args.action == "add":
        expected = golden.parse_letters_spec(args.courriers) if args.courriers else None
        path = golden.save_case(config, db, args.lot, expected)
        _say(f"{OK} Cas étalon enregistré : {path}")
        return 0
    results = golden.evaluate(config)
    if not results:
        _say("Aucun cas étalon. Validez le découpage d'un lot dans l'interface, ou `companix golden add`.")
        return 0
    for result in results:
        m = result.metrics
        marker = OK if m["letter_accuracy"] == 1.0 else WARN
        _say(
            f"{marker} {result.name} : {int(m['letters_exact'])}/{int(m['letters_expected'])} courriers exacts, précision des bornes {m['boundary_precision']:.2f}, rappel {m['boundary_recall']:.2f}"
        )
        if m["letter_accuracy"] < 1.0 and args.detail:
            _say(f"       attendu : {result.expected}")
            _say(f"       obtenu  : {result.actual}")
    total = golden.summarize(results)
    _say()
    _say(
        f"{int(total['cases'])} lot(s), {int(total['letters'])} courriers : exactitude {total['letter_accuracy']:.1%}, précision {total['boundary_precision']:.2f}, rappel {total['boundary_recall']:.2f}"
    )
    return 0


# ------------------------------------------------------------------------------------------------
# demo / cloudflare
# ------------------------------------------------------------------------------------------------


def cmd_demo(args: argparse.Namespace) -> int:
    from companix.demo import RECIPIENT_NAME, build_demo_batch

    try:
        truth = build_demo_batch(args.sortie, scan=args.scan)
    except RuntimeError as exc:
        _say(f"{FAIL} {exc}")
        return 1
    _say(
        f"{OK} Lot de démonstration écrit : {args.sortie} ({truth.page_count} pages, {len(truth.letters)} courriers fictifs)."
    )
    _say(f"Destinataire fictif : « {RECIPIENT_NAME} » (à mettre dans [recipient] names pour l'essai).")
    return 0


def cmd_cloudflare(args: argparse.Namespace) -> int:
    config = _config(args)
    if not config.config_path.exists():
        write_default_config(config.home)
    if args.action == "desactiver":
        update_config_file(config.config_path, "server", {"auth_mode": "local"})
        _say(f"{OK} Mode local rétabli. Redémarrer companix.")
        return 0
    if args.action == "prive":
        server = config.server
        server.auth_mode = "prive"
        server.private_host = normalize_host(args.hote)
        problems = config.problems()
        for problem in problems:
            _say(f"{FAIL} {problem}")
        if problems:
            _say("Rien n'a été modifié.")
            return 2
        update_config_file(
            config.config_path, "server", {"auth_mode": "prive", "private_host": server.private_host}
        )
        _say(
            f"{OK} Accès par le réseau privé Cloudflare configuré : http://{server.private_host}:{server.port}"
        )
        _say("Redémarrer companix, puis `companix cloudflare verifier`.")
        return 0
    if args.action == "activer":
        server = config.server
        server.auth_mode = "cloudflare"
        server.cf_team_domain = normalize_team_domain(args.equipe)
        server.cf_aud = args.aud.strip()
        server.public_host = normalize_host(args.hote)
        server.allowed_emails = [
            e.strip().lower() for e in (args.email or []) if e.strip()
        ] or server.allowed_emails
        problems = config.problems()
        for problem in problems:
            _say(f"{FAIL} {problem}")
        if problems:
            _say("Rien n'a été modifié.")
            return 2
        update_config_file(
            config.config_path,
            "server",
            {
                "auth_mode": "cloudflare",
                "cf_team_domain": server.cf_team_domain,
                "cf_aud": server.cf_aud,
                "public_host": server.public_host,
                "allowed_emails": server.allowed_emails,
            },
        )
        _say(f"{OK} Accès Cloudflare Access configuré pour https://{server.public_host}")
        _say(f"     équipe {server.cf_team_domain}, adresses autorisées : {', '.join(server.allowed_emails)}")
        _say("Redémarrer companix, puis `companix cloudflare verifier`.")
        return 0
    # verifier
    from companix.web.auth import fetch_jwks

    if config.server.auth_mode == "local":
        _say(
            f"{WARN} Mode local : l'accès distant n'est pas activé "
            "(`companix cloudflare prive …` ou `companix cloudflare activer …`)."
        )
        return 1
    problems = config.problems()
    for problem in problems:
        _say(f"{FAIL} {problem}")
    if problems:
        return 2
    if config.server.auth_mode == "prive":
        server = config.server
        points_here, detail = _loopback_resolution(server.private_host)
        if not points_here:
            _say(
                f"{FAIL} {server.private_host} ne désigne pas ce PC ({detail}) : le tunnel ne trouvera pas "
                "companix. Lancer scripts\\hosts.ps1 (droits d'administrateur)."
            )
            return 1
        _say(f"{OK} {server.private_host} désigne bien ce PC ({detail}).")
        _say(
            "Dernier contrôle, depuis un appareil inscrit, application Cloudflare One connectée : "
            f"ouvrir http://{server.private_host}:{server.port}/"
        )
        return 0
    try:
        keys = fetch_jwks(config.cf_certs_url).get("keys", [])
    except Exception as exc:  # noqa: BLE001 - diagnostic
        _say(f"{FAIL} Clés publiques injoignables sur {config.cf_certs_url} : {exc}")
        return 1
    _say(f"{OK} {len(keys)} clé(s) publique(s) lue(s) pour {config.server.cf_team_domain}.")
    _say(
        f"{OK} Hôte public : {config.server.public_host} ; adresses autorisées : {', '.join(config.server.allowed_emails)}."
    )
    _say(
        "Dernier contrôle, depuis un autre appareil : ouvrir l'adresse publique ; Cloudflare doit demander une connexion."
    )
    return 0


# ------------------------------------------------------------------------------------------------
# Analyse des arguments
# ------------------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="companix",
        description="Secrétaire IA locale : découpe, lit et résume le courrier d'entreprise scanné.",
    )
    parser.add_argument("--home", help="dossier de données (défaut : COMPANIX_HOME ou ~/companix-data)")
    parser.add_argument("--version", action="version", version=f"companix {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="commande")

    p = sub.add_parser("init", help="créer le dossier de données et la configuration")
    p.add_argument("--societe", action="append", help="raison sociale du destinataire (répétable)")
    p.add_argument("--email", action="append", help="adresse autorisée pour l'accès distant (répétable)")
    p.add_argument("--yes", action="store_true", help="ne poser aucune question")
    p.add_argument("--force", action="store_true", help="réécrire une configuration existante")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("doctor", help="vérifier l'installation")
    p.add_argument(
        "--essai", action="store_true", help="demander une réponse au modèle et mesurer l'usage du GPU"
    )
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("serve", help="lancer l'interface web et la file de traitement")
    p.add_argument("--port", type=int, help="port d'écoute (défaut : celui de la configuration)")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("process", help="traiter un ou plusieurs PDF tout de suite, sans le serveur")
    p.add_argument("fichiers", nargs="+", help="PDF de lot")
    p.add_argument("--sans-modele", action="store_true", help="découpage et QR-factures seulement")
    p.add_argument("--json", action="store_true", help="résultat en JSON")
    p.set_defaults(func=cmd_process)

    p = sub.add_parser("list", help="lister les lots")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("reanalyze", help="rédiger les fiches manquantes (après une panne du modèle)")
    p.add_argument("--lot", type=int, help="limiter à un lot")
    p.add_argument("--tout", action="store_true", help="refaire aussi les fiches déjà rédigées")
    p.set_defaults(func=cmd_reanalyze)

    p = sub.add_parser("golden", help="jeu étalon du découpage")
    gsub = p.add_subparsers(dest="action", required=True, metavar="action")
    g = gsub.add_parser("add", help="enregistrer un lot comme cas étalon")
    g.add_argument("lot", type=int, help="identifiant du lot")
    g.add_argument(
        "--courriers", help="découpage juste, pages à partir de 1 : « 1-2,3,4-6 » (défaut : découpage actuel)"
    )
    g = gsub.add_parser("eval", help="rejouer le découpage sur le jeu étalon")
    g.add_argument("--detail", action="store_true", help="montrer les écarts")
    p.set_defaults(func=cmd_golden)

    p = sub.add_parser("demo", help="écrire un lot de démonstration fictif")
    p.add_argument("sortie", help="fichier PDF à écrire")
    p.add_argument("--scan", action="store_true", help="pages en image, sans couche texte")
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("cloudflare", help="activer ou vérifier l'accès distant par Cloudflare")
    csub = p.add_subparsers(dest="action", required=True, metavar="action")
    c = csub.add_parser("prive", help="répondre sous un nom privé, par le réseau privé Cloudflare")
    c.add_argument("--hote", default="companix.internal", help="nom privé (défaut : companix.internal)")
    c = csub.add_parser(
        "activer", help="adresse publique : exiger un jeton Cloudflare Access sur chaque requête"
    )
    c.add_argument(
        "--equipe", required=True, help="domaine d'équipe (ex. monequipe ou monequipe.cloudflareaccess.com)"
    )
    c.add_argument("--aud", required=True, help="Application Audience (AUD) Tag de l'application Access")
    c.add_argument("--hote", required=True, help="nom public (ex. courrier.exemple.ch)")
    c.add_argument(
        "--email", action="append", help="adresse autorisée (répétable ; défaut : celles de la configuration)"
    )
    csub.add_parser("verifier", help="contrôler la configuration de l'accès distant")
    csub.add_parser("desactiver", help="revenir au mode local")
    p.set_defaults(func=cmd_cloudflare)

    return parser


def main(argv: list[str] | None = None) -> int:
    _setup_console()
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except ValueError as exc:
        _say(f"{FAIL} {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
