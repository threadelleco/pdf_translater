# Crochet PDF Studio – online version

This repo has two projects:

| Folder | What it is |
|---|---|
| `/` (this folder) | **crochet-web-app**: the latest online version (login, PDF editor, translator). Main project. |
| [`crochet-pdf-tool/`](crochet-pdf-tool/) | The older PC-only version (separate editor and translator apps). Kept for reference. See its own README. |

One website with two parts:
* **Edit a PDF** – the Canva-style editor (text, fonts, pictures, export).
* **Translate a PDF** – a separate screen. English, French, Spanish, German,
  Italian with the **free** engine (Argos Translate, runs on the server).
  **Roman Urdu** and better quality with **AI** (your own Anthropic key, switch in Settings).

Website language (menu at the top): Urdu, English, German, Spanish, Italian, French.
Login with one password. Files are deleted by themselves after 30 days
(change it in Translator > Settings).

## Put it on a server (Oracle Cloud Always Free, Ubuntu)
1. Copy this folder to the server as `~/crochet-app`.
2. `bash ~/crochet-app/deploy/setup-server.sh`
3. Open the address it prints (`https://<ip>.sslip.io`). It also prints the first password.
4. In the Oracle website, the subnet's Security List needs ingress rules for TCP 80 and 443.

Update later: copy the new folder over `~/crochet-app`, then `bash ~/crochet-app/deploy/update-server.sh`.

## Run on a Windows PC instead
Double-click **Start.bat** (first start installs everything, 5-10 minutes),
then the browser opens http://127.0.0.1:8080.

## Commands
    python server.py run --host 127.0.0.1 --port 8080
    python server.py set-password
    python server.py install-free-langs
    python server.py cleanup            # delete old files now

Data (PDFs, settings, API key) lives in `CROCHET_DATA` (default `./data`).
Test without translation engines: `CROCHET_TRANSLATE_PROVIDER=stub`.

## Not in this repo (on purpose)
These stay only on the PC or server and are ignored by git (see `.gitignore`):
* `data/` – your PDFs, designs, settings, password hash, secret key and API key.
* `.venv/`, `__pycache__/` – made again by Start.bat / `pip install -r requirements.txt`.
* `translations/*.json` – saved translations of a real pattern.
* Generated PDFs, `out/`, `work/`, zip files, `.env`, `api_key.txt`.
