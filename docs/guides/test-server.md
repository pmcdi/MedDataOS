# Let other people use it

On your own machine, `pixi run serve` needs no login. To let others use it, such as testers reaching a server over the hospital VPN, give it a password. They open the URL, log in, and add and open patients from the page.

## How it works

MedDataOS starts with no patients. Each one added gets its own server process when first opened, on a local port from `GATEWAY_FIRST_PORT` (default 9100) up. The process listening on `HOST:PORT` serves the page at `/`, with the patients in its sidebar, and passes `/p/<id>/...` to that patient's server. Those servers listen on `127.0.0.1` only.

Patients, chats and logs are kept in the project's `.meddataos/` folder. [Storage](../reference/storage.md#the-project) lists what is where and how to remove a patient.

## Let them in

In `.env`:

```bash
HOST=0.0.0.0           # or the server's VPN address
PORT=8080
GATEWAY_USER=tester
GATEWAY_PASSWORD=<a long random password>
```

With `HOST` set to anything but this machine, `pixi run serve` refuses to start without `GATEWAY_PASSWORD`. A VPN decides who is on the network, not who may open the page, so keep the password even there. Send testers the URL and the login, and ask IT to open `PORT` (only that one) to the VPN range.

## Adding patients

With a password set, patients are added by uploading a folder from the browser. Adding one by its path on the server is off, since it would let anyone with the login open any folder the server can read.

Press **+** beside **Patients**, then **Choose folder…**, and pick a patient's folder. The pop-up shows the file count and size, and a name you can change; check them and press **Add**. One folder is one patient. Hidden files are left out.

## HTTPS

The login travels in every request. Over plain HTTP it is readable on the network path, which a VPN tunnel covers up to the server; for HTTPS, put it behind a proxy that holds a certificate, such as Caddy or nginx.

## Keep it running

To keep it up after you log out, run it under systemd, or in `tmux` for a short test:

```ini
# /etc/systemd/system/meddataos.service
[Unit]
Description=MedDataOS test server
After=network-online.target

[Service]
User=meddataos
WorkingDirectory=/srv/meddataos/app
ExecStart=/home/meddataos/.pixi/bin/pixi run serve
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

## Before you invite people

- **Data.** Everyone with the login can add patients and open every patient, including those others added. The model sees the files it reads, so each question sends parts of the case to the model provider. Use synthetic or public de-identified cases unless your ethics approval and the model agreement cover real ones.
- **Capacity.** Each patient runs its own server process from when it is first opened until MedDataOS stops, so memory use grows with the number of patients. Nothing limits that number; `GATEWAY_MAX_UPLOAD_GB` limits each upload.
- **Cost.** Each case server builds its notes ledger when its patient is first opened (one model call per new note, then cached), and every question makes several model calls. Set a spending limit on the key.
- **Outbound access.** The server must reach the model endpoint; test with `curl -I` from the server before inviting anyone.
- **Feedback.** Testers' chats, pins and reviews end up in `.meddataos/`; back it up.
