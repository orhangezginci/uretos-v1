# uretOS – The Manufacturing Operating System

uretOS connects the machines on a shopfloor, records what they do, and shows it live. A connector box in the factory finds machines over OPC UA by itself, registers them and sends their values. uretOS stores the history per customer and serves it to browser cockpits, together with the crew that works on the machines.

> **Project status: in development, not ready for production.** There is no user login yet, and all passwords in this repository are development defaults. Read [Security](#security) before you run uretOS anywhere other than your own computer.

## Contents

- [What uretOS does](#what-uretos-does)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [Connect a real shopfloor](#connect-a-real-shopfloor)
- [Demo shopfloor](#demo-shopfloor)
- [APIs](#apis)
- [Data storage](#data-storage)
- [Configuration](#configuration)
- [Development](#development)
- [Operation and troubleshooting](#operation-and-troubleshooting)
- [Security](#security)
- [Known limits](#known-limits)
- [Repository layout](#repository-layout)
- [License](#license)

## What uretOS does

| Area | What works today |
|---|---|
| **Machine discovery** | Connector boxes find OPC UA servers by mDNS, also several machines behind one server. Nobody enters machines by hand. |
| **Machine identity** | A machine is recognised by manufacturer and serial number. It keeps its ID when it is renamed or gets a new address. |
| **Live data** | Status, temperature, produced parts, operating hours, machine state and operation mode, pushed to the browser. |
| **Offline detection** | A machine without data for 90 seconds is shown as offline. A machine that reports no status is shown as "no status", never as OK. |
| **History** | Every status change and every measurement is kept. Times without data are marked as gaps. |
| **Crew** | Members with role, level and skills, assigned to one or more machines. The server checks the level a machine requires. |
| **Customers** | Each customer (tenant) gets a database container of its own. |

Two browser applications use uretOS:

- **[uretos-shell](https://github.com/orhangezginci/uretos-shell)**: the entry point for every user. It activates the PC, logs users in and opens the modules. It has its own repository.
- **[uretos-cockpit](https://github.com/orhangezginci/uretos-cockpit)**: the 3D shopfloor with live machines, history and crew assignment. It has its own repository.
- **Crew module** (`tools/crew-management-cockpit-poc`): creates, edits and deletes crew members. It is a prototype.

## Architecture

```mermaid
flowchart TB
    subgraph floor["Shopfloor, outside uretOS"]
        real["Real machines<br/>OPC UA servers"]
        sim["Demo: simulated machines<br/>shopfloor.yaml"]
    end
    box["Connector box<br/>finds and reads machines"]
    real -->|OPC UA| box
    sim -->|OPC UA| box
    subgraph uretos["uretOS"]
        gateway["gateway-api<br/>port 8080"]
        bus{{"RabbitMQ<br/>commands, queries, events"}}
        services["Domain services<br/>tenants, boxes, machines,<br/>crew, history, value lists"]
        system[("system-postgres<br/>tenants, boxes, value lists")]
        tenant[("TimescaleDB per customer<br/>machines, crew, history")]
        bff["shopfloor-bff-api<br/>live data and history"]
        crew["crew-api"]
        traefik["Traefik<br/>port 8888"]
    end
    box -->|HTTP| gateway
    gateway <--> bus
    bus <--> services
    services --> system
    services --> tenant
    bff <--> bus
    bff -->|boxes, machines| gateway
    crew <--> bus
    traefik --> bff
    traefik --> crew
    browser["Browser cockpits"] --> traefik
```

### Principles

1. **uretOS does not know the simulator.** It only sees OPC UA servers. Everything simulated is in `tools/`, `shopfloor.yaml` and `scenarios/`, and uretOS runs without it.
2. **Commands and queries are separate.** Services that change data and services that read data are different programs, for example `crew-command-service` and `crew-query-service`.
3. **Services talk through RabbitMQ.** Messages are CloudEvents, described in [`contracts/cloudevent-v1.0.json`](contracts/cloudevent-v1.0.json). There is one exception: `shopfloor-bff-api` reads boxes and machines from `gateway-api` over HTTP.
4. **No shared code library.** Each service has its own copy of the few helpers it needs, so it can be changed and released alone.
5. **Customers are separated by database.** The customer of a machine comes from its connector box, never from the message content.

### Message flow

All messages use the topic exchange `uretos.events`. The type is also the routing key: `uretos.<domain>.<command|query|event>.<name>`.

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as crew-api
    participant Q as RabbitMQ
    participant S as crew-command-service
    participant D as Customer database
    participant L as shopfloor-bff-api
    B->>A: PUT /crew/{member}/machines/{machine}
    A->>Q: uretos.crew.command.assign
    Q->>S: command
    S->>D: check the level, save
    S->>Q: uretos.crew.event.assigned
    Q->>A: result
    A->>B: 200
    Q->>L: event
    L->>B: live update for all cockpits of the customer
```

### Services

| Service | Task |
|---|---|
| `gateway-api` | Entry point for connector boxes and administration |
| `shopfloor-bff-api` | Overview, history and live stream for the cockpits |
| `crew-api` | Entry point for everything about the crew |
| `auth-api` | PC activation, login and session JWT |
| `admin-api` | Licences, activation keys and users, only for the operator of uretOS |
| `tenant-provisioning-service` | Creates the containers of a new customer |
| `tenant-command-service`, `tenant-query-service` | Customer registry |
| `connector-box-command-service`, `connector-box-query-service` | Registration and pairing of boxes |
| `machine-command-service`, `machine-query-service` | Machine registration, identity and limits |
| `crew-command-service`, `crew-query-service` | Members, assignments and required levels |
| `user-command-service`, `user-query-service` | Users, roles and login sessions |
| `licence-command-service`, `licence-query-service` | Licences, activated PCs and the activation log |
| `lov-command-service`, `lov-query-service` | Value lists in several languages, for example crew roles |
| `timescale-writer-service`, `timescale-query-service` | History of status and measurements |
| `connector-box-poller` | The software of the connector box; it runs in the factory, not on the uretOS server |

## Quick start

You need:

- Docker with Docker Compose v2 (`docker compose version`)
- Python 3 and `curl` for the demo setup, on macOS or Linux
- Free ports 5432, 5672, 8080, 8090, 8888 and 15672; the demo also uses 4840 to 4847
- Node.js 20 or newer, only for the browser applications

```bash
git clone https://github.com/orhangezginci/uretos-v1.git
cd uretos-v1
docker network create uretos-tenant-net   # only once
```

### Option A: uretOS with the demo shopfloor

The fastest way to see something. It creates a demo customer, two connector boxes and eight simulated CNC machines.

> **Warning: `start.sh` is a reset.** It deletes the system database with the registrations of **all** customers, and the demo customer with all its data. Use it for the first start or to begin again, never on an installation you want to keep.

```bash
./start.sh
```

The script ends with a report of all boxes and machines. The machines are then available here:

```bash
curl "http://localhost:8888/api/v1/shopfloor?tenant_id=schwarzwald-metallwaren"
```

A new demo has no crew. This adds 24 example members; run it only once, a second run adds them again:

```bash
python3 scripts/seed_crew.py
```

To see everything in 3D, start the cockpit from its own repository:

```bash
git clone https://github.com/orhangezginci/uretos-cockpit.git ../uretos-cockpit
cd ../uretos-cockpit && npm install && npm run dev
```

If the cockpit is already next to this folder with its packages installed, `start.sh` starts it for you.

The cockpit shows the shopfloor of the logged-in customer. So create a licence for `schwarzwald-metallwaren` in the [admin panel](#admin-panel), then [activate the PC and log in](#first-login-of-a-customer) in the shell. After every `start.sh` this is needed again, because it also deletes accounts and licences.

### Option B: only uretOS

```bash
docker compose up -d
curl http://localhost:8080/healthz
```

uretOS then waits for customers and connector boxes. Continue with [Connect a real shopfloor](#connect-a-real-shopfloor).

### Addresses

| Address | What it is |
|---|---|
| <http://localhost:8080> | `gateway-api`, for connector boxes and administration |
| <http://localhost:8888/api/v1/...> | `shopfloor-bff-api`, `crew-api`, `auth-api` and `admin-api` through Traefik, for browsers |
| <http://localhost:8090/dashboard/> | Traefik dashboard |
| <http://localhost:15672> | RabbitMQ management, user `uretos`, password in `docker-compose.yml` |
| `localhost:5432` | System database, credentials in `docker-compose.yml` |

## Connect a real shopfloor

You can do steps 1 and 2 with the commands below, or create the customer and the box in the [admin panel](#admin-panel).

**1. Create the customer.** The ID uses lower-case letters, digits and hyphens. This starts a database container and takes a few seconds.

```bash
curl -X POST http://localhost:8080/v1/tenants \
  -H "Content-Type: application/json" \
  -d '{"tenant_id": "my-company"}'
```

**2. Register the box.** You choose the hardware ID; it must be unique.

```bash
curl -X POST http://localhost:8080/v1/connector-boxes \
  -H "Content-Type: application/json" \
  -d '{"tenant_id": "my-company", "hardware_id": "box-hall-1", "mac_address": "00:11:22:33:44:55"}'
```

**3. Start the box** on a Linux computer in the same network as the machines. It needs this repository, OPC UA access to the machines and HTTP access to the gateway.

```bash
BOX_HARDWARE_ID=box-hall-1 GATEWAY_URL=http://<uretos-server>:8080 \
  docker compose -f connector-box.yaml up -d
```

The box pairs itself when it starts: it reports to the gateway with its ID, is paired on first contact, and then looks for machines. If it is not registered yet, it keeps trying until it is.

Docker Desktop on macOS and Windows does not pass mDNS on, so a box there finds no machines in your network.

**4. Check the result.** After about a minute the machines are listed:

```bash
curl "http://localhost:8080/v1/machines?tenant_id=my-company"
```

### Admin panel

An internal page for the operator of uretOS: customers, licences with activation keys, users and connector boxes.

Create your own account first. This works only once, and the password is not shown while you type:

```bash
docker compose exec auth-api python create_super_admin.py
```

Then start the panel:

```bash
python3 -m venv .venv && source .venv/bin/activate   # .venv only once
pip install -r tools/admin-panel/requirements.txt
streamlit run tools/admin-panel/app.py
```

Open <http://localhost:8501> and log in with this account. `URETOS_URL` (default `http://localhost:8888`) and `GATEWAY_URL` (default `http://localhost:8080`) select another uretOS server.

A new customer needs a licence. It has one activation key and a maximum number of PCs. The key and the start passwords of new users are shown only once, because uretOS stores nothing but their hashes.

### First login of a customer

Create a licence for the customer in the admin panel and hand over the activation key. Then start the shell on the customer's PC:

```bash
git clone https://github.com/orhangezginci/uretos-shell.git ../uretos-shell
cd ../uretos-shell && npm install && npm run dev
```

Open <http://localhost:5173>. The shell asks for the activation key once per PC, then for the first admin of the customer, and from then on only for the login. A different browser on the same PC counts as another workplace. `VITE_URETOS_URL` selects another uretOS server; it must have the same host name as the shell.

The cockpit (<http://localhost:3000>) and the crew module (<http://localhost:3002>, start it with `npm install && npm run dev` in `tools/crew-management-cockpit-poc`) use the same login and show the data of this customer. They also work in a browser tab of their own, as long as somebody is logged in. Always open them with `localhost`, or with the host name of the uretOS server.

### What a machine needs

The box expects an OPC UA server that announces itself by mDNS (`_opcua-tcp._tcp`) and accepts connections without login. It finds machines in the folder structures of the OPC UA standards *Machinery* and *Device Integration*, in known vendor structures, and otherwise by typical names.

Every value is optional. The box sends what the machine has:

| Value | OPC UA names it looks for |
|---|---|
| Status | `DeviceHealth`, otherwise `MachineStatus` or `Status` |
| Temperature | `Temperature`, `Temp`, `CNC_Temperature` |
| Produced parts | `PartsProducedInLifetime`, `PartCount`, `ProducedParts` |
| Spindle | `IsRotating` |
| Hours | `OperationDuration`, `PowerOnDuration` |
| State and mode | `MachineryItemState`, `MachineryOperationMode` |

A machine without a serial number is recognised only by its name, so renaming it creates a new machine.

One box handles up to five machines. Several boxes of a customer share the machines among themselves.

## Demo shopfloor

The demo is a Compose project of its own with its own network. Its boxes reach uretOS only through the gateway, like real ones. After the first setup with `start.sh` you can switch it on and off without losing data:

```bash
docker compose -f shopfloor.yaml up -d
docker compose -f shopfloor.yaml down
```

### Scenarios

`start.sh` can set up other shopfloors. The [warning above](#option-a-uretos-with-the-demo-shopfloor) applies to each of them.

| Command | Machines | Boxes |
|---|---|---|
| `./start.sh` | 8 servers with one machine each | 2 |
| `./start.sh mixed` | 10, on single and shared servers | 2 |
| `./start.sh gateways` | 30, on 5 servers with 6 machines each | 6 |
| `./start.sh overflow` | 30, more than the boxes can take | 2 |
| `./start.sh -f <file>` | your own shopfloor file | |

The files in `scenarios/` are generated. Change `scripts/gen_scenarios.py` and run it, not the files themselves.

### Virtual shift

Lets the eight machines of `shopfloor.yaml` work, set up, pause and fail on their own. `demo` is a fast version for presentations; without it, the day runs in real time.

```bash
SHIFT_PROFILE=demo docker compose -f tools/shift-sim/compose.yaml up -d --build
docker compose -f tools/shift-sim/compose.yaml down   # before you stop the demo shopfloor
```

### Control machines by hand

`sim-ctrl` sets status, temperature and more directly in the simulator, and starts or ends a fault. A change by hand pauses the virtual shift of that machine for ten minutes.

```bash
python3 tools/sim-ctrl/server.py   # http://127.0.0.1:8099
```

## APIs

None of the APIs has a login yet.

### gateway-api (port 8080)

| Method and path | Purpose |
|---|---|
| `POST /v1/tenants`, `GET /v1/tenants` | Create and list customers |
| `POST /v1/connector-boxes`, `GET /v1/connector-boxes` | Register and list boxes |
| `GET /v1/connector-boxes/{hardware_id}/machines` | Machines of a box |
| `GET /v1/machines?tenant_id=` | Machines of a customer |
| `GET /healthz` | Health check |

Used by the connector boxes themselves: `POST /v1/connector-boxes/handshake`, `/pair`, `/autoscan`, `/discovered` and `/status`, `GET /v1/connector-boxes/status` and `/active-scan`, `POST /v1/telemetry`, `PATCH /v1/machines/{machine_id}/status`.

### shopfloor-bff-api (port 8888)

| Method and path | Purpose |
|---|---|
| `GET /api/v1/shopfloor?tenant_id=` | Boxes and machines with their latest values |
| `GET /api/v1/shopfloor/stream?tenant_id=` | Live updates as Server-Sent Events |
| `GET /api/v1/shopfloor/machines/{id}/telemetry?tenant_id=&limit=` | Latest measurements |
| `GET /api/v1/shopfloor/machines/{id}/status?tenant_id=&limit=&hours=` | Status changes; with `hours` (1 to 168) also periods including gaps |
| `GET /api/v1/shopfloor/lov?lov_type=crew_role&lang=de` | Value list in one language |

Watch the live stream in a terminal:

```bash
curl -N "http://localhost:8888/api/v1/shopfloor/stream?tenant_id=schwarzwald-metallwaren"
```

### crew-api (port 8888)

| Method and path | Purpose |
|---|---|
| `GET /api/v1/crew?tenant_id=` | Members with their machines |
| `POST /api/v1/crew` | Create a member |
| `PATCH /api/v1/crew/{member_id}` | Change a member |
| `DELETE /api/v1/crew/{member_id}?tenant_id=` | Delete a member |
| `PUT /api/v1/crew/{member_id}/machines/{machine_id}` | Assign to a machine |
| `DELETE /api/v1/crew/{member_id}/machines/{machine_id}?tenant_id=` | Remove from a machine |
| `PUT /api/v1/crew/machines/{machine_id}/requirement` | Set the level a machine requires |

`POST`, `PATCH` and `PUT` take a JSON body with `tenant_id`. Levels go from 1 to 4. A member is `available`, at a `station` or in `training`; members in training cannot be assigned to machines that require level 3 or higher.

### auth-api (port 8888)

| Method and path | Purpose |
|---|---|
| `GET /api/v1/auth/workplace` | Is this PC activated, does the customer still need a first admin? |
| `POST /api/v1/auth/activate` | Activate this PC: `key`, `name` |
| `POST /api/v1/auth/first-admin` | Create the first admin: `email`, `name`, `password` |
| `POST /api/v1/auth/login` | Log in: `email`, `password` |
| `POST /api/v1/auth/system/login` | Log in as `super_admin`, without an activated PC |
| `POST /api/v1/auth/refresh` | Renew the session JWT |
| `GET /api/v1/auth/me` | Who is logged in |
| `POST /api/v1/auth/password` | Change the own password: `current_password`, `new_password` |
| `POST /api/v1/auth/logout` | Log out |

The login is kept in cookies that scripts cannot read, so browser calls need `credentials: "include"`. The session JWT is valid for 15 minutes, a login for 12 hours. Roles are `super_admin` (operator of uretOS), `admin` and `user` (customer).

### admin-api (port 8888)

Traefik lets only a logged-in `super_admin` through.

| Method and path | Purpose |
|---|---|
| `GET /api/v1/admin/licences` | All licences with their activated PCs |
| `POST /api/v1/admin/tenants/{id}/licence` | Create a licence: `max_workplaces`; returns the activation key once |
| `PATCH /api/v1/admin/tenants/{id}/licence` | Change `max_workplaces` or `status` (`active`, `blocked`) |
| `POST /api/v1/admin/tenants/{id}/licence/key` | Replace the activation key |
| `DELETE /api/v1/admin/tenants/{id}/workplaces/{workplace_id}` | Release a PC |
| `GET`, `POST /api/v1/admin/tenants/{id}/users` | List or create users; returns the start password once |
| `PATCH`, `DELETE /api/v1/admin/tenants/{id}/users/{user_id}` | Change, block or delete a user |
| `POST /api/v1/admin/tenants/{id}/users/{user_id}/password` | New start password |

## Data storage

| Database | Content |
|---|---|
| `uretos-system-postgres` | Customers and their database access, licences, activated PCs, `super_admin` accounts, connector boxes, value lists |
| `tenant-<id>-postgres`, one per customer | `users`, `user_sessions`, `machines`, `crew_members`, `crew_assignments`, `crew_machine_requirements`, `machine_states`, `telemetry` |

`machine_states` (only changes) and `telemetry` (a row about every 3 seconds per machine) are TimescaleDB time-series tables. Eight machines running all day add about 230,000 telemetry rows. Nothing is deleted, compressed or summarised automatically yet.

Each customer also gets a Redis container and a RabbitMQ area of its own. The services do not use them yet.

**Backup:** there is no automatic one. This saves a customer's database to a file:

```bash
docker exec tenant-my-company-postgres \
  sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > my-company.sql
```

## Configuration

Services are configured with environment variables. These are the ones you are most likely to change; to use one that is not in the Compose file yet, add it there.

| Variable | Service | Default | Meaning |
|---|---|---|---|
| `BOX_HARDWARE_ID` | connector box | none, required | ID of the box in uretOS |
| `GATEWAY_URL` | connector box | none, required in `connector-box.yaml` | Address of the gateway |
| `POLL_INTERVAL_SECONDS` | connector box | 10 (5 in the Compose files) | Seconds between two scans |
| `POLL_INTERVAL` | connector box | 3 | Seconds between two readings of a machine |
| `MAX_MACHINES_PER_BOX` | `machine-command-service`, `shopfloor-bff-api` | 5 | Keep both the same |
| `MACHINE_OFFLINE_SECONDS` | `shopfloor-bff-api` | 90 | Without data for this long, a machine is offline |
| `NO_DATA_SECONDS` | `timescale-query-service` | 90 | From this length, a pause in the data is a gap in the history |
| `RABBITMQ_URL`, `SYSTEM_DB_URL` | most services | development values | Access to broker and system database |
| `CONNECTOR_BOX_JWT_SECRET` | `connector-box-command-service` | development value | Signs the token a box gets when it is paired |

## Development

The services are written in Python 3.12 with Flask, FastAPI, SQLAlchemy and Pika. After a change, rebuild only the service you changed:

```bash
docker compose up -d --build --no-deps crew-command-service
docker compose logs -f crew-command-service
```

### Tests

These tests change nothing in the running system. The first three need the demo shopfloor.

```bash
docker exec -i uretos-connector-box-01 python - < scripts/test_box_machine_ids.py
docker exec -i uretos-connector-box-01 python - < scripts/test_opc_inspection.py
docker exec -i uretos-connector-box-01 python - < scripts/test_unusual_machines.py
docker exec -i uretos-machine-command-service python - < scripts/test_machine_identity.py
docker exec -i uretos-shopfloor-bff-api python - < scripts/test_machine_online.py
docker exec -i timescale-writer-service python - < scripts/test_history_writer.py
docker exec -i uretos-timescale-query python - < scripts/test_history_periods.py
python3 scripts/test_lov_e2e.py
python3 scripts/test_virtual_shift.py
```

These start throwaway containers of their own:

```bash
scripts/test_first_status.sh
scripts/test_status_table.sh
scripts/test_users.sh
scripts/test_licences.sh
scripts/test_login.sh
scripts/test_admin.sh   # needs .venv with the requirements of the admin panel
```

`scripts/test_crew_api_e2e.py`, `test_machine_registration_e2e.py` and `test_tenant_provisioning_e2e.py` write test data into the running system. Use them only on a development system.

### Add a service

1. Decide whether it changes data (command) or reads it (query), and keep the two apart.
2. Copy `cloudevents.py` and the contract file from an existing service.
3. Use message types of the form `uretos.<domain>.<command|query|event>.<name>`.
4. Take the customer from the message envelope and read its database access from the system database.
5. Add the service to `docker-compose.yml` and to the [table above](#services).

## Operation and troubleshooting

```bash
docker compose ps                         # state of all services
docker compose logs -f gateway-api        # logs of one service
docker compose down                       # stop uretOS, data stays
docker compose up -d                      # start it again
```

The database containers of customers are not part of the Compose file and keep running after `docker compose down`.

> **Deletes data:** `docker compose down -v` removes the system database, `./start.sh` additionally the demo customer, and `scripts/reset-dev.sh` **all** customers.

| Problem | What to check |
|---|---|
| `network uretos-tenant-net ... could not be found` | Run `docker network create uretos-tenant-net`. |
| Connector box stops at once | `BOX_HARDWARE_ID` is missing. The log says so. |
| Box runs but finds no machines | Its ID must be registered in uretOS, and it must be in the same network as the machines. The machines must announce themselves by mDNS. |
| Machine found but not assigned | All boxes of the customer are full (five machines each), or several machines have the same name and no unique serial number. See the box log. |
| Machine is offline | The box log shows whether the OPC UA connection fails. |
| Machine shows "no status" | It has none of the status values listed under [What a machine needs](#what-a-machine-needs). |
| "Bitte melden Sie sich zuerst in uretOS an." | Log in at the shell in the same browser. The address needs the same host name as uretOS and must be listed in `AUTH_ALLOWED_ORIGINS`. |
| Cockpit is empty | Open `http://localhost:8888/api/v1/shopfloor?tenant_id=<id>`. If this answers, check the settings of the cockpit. |

## Security

uretOS in its current state belongs on a development computer or in a closed test network.

- **The login does not protect everything yet.** Only `admin-api` requires it on the server; cockpit and crew module ask for the login, but the APIs behind them do not. Anyone who can reach ports 8080 or 8888 can still read and change the shopfloor and crew data of every customer, and create customers and boxes.
- **HTTPS.** The login cookies are sent without encryption until uretOS runs behind HTTPS. Then set `AUTH_COOKIE_SECURE=true` and `AUTH_ALLOWED_ORIGINS` to the addresses of the browser modules.
- **Weak box pairing.** The hardware ID is enough to pair a box. The pairing token is created but not checked.
- **Stored passwords.** The generated database and broker passwords of the customers are stored unencrypted in the system database.
- **Development passwords.** Broker, databases and the token secret use values that are public in this repository.
- **Open administration.** The Traefik dashboard has no password. RabbitMQ and the system database are reachable from the network.
- **Docker access.** `tenant-provisioning-service` creates containers through a Docker proxy. Whoever controls that proxy controls the host.
- **No encryption.** HTTP, RabbitMQ and OPC UA connections are unencrypted.

Before real use, at least login, own secrets, TLS and closed ports are needed.

## Known limits

- OPC UA servers that require a login or certificates cannot be connected.
- Machines that do not announce themselves by mDNS are not found.
- The connector box was tested with simulated OPC UA servers, not yet with a real machine.
- History is not compressed or summarised, and there is no automatic backup.
- The crew module is fixed to the demo customer and `localhost`.
- Operating messages and the user interfaces are partly in German.

## Repository layout

```text
.
├── docker-compose.yml     uretOS itself: services, broker, system database
├── connector-box.yaml     one connector box in the factory
├── shopfloor.yaml         demo shopfloor: simulators and two boxes
├── shopfloor.yaml.1 - .3  variants of the demo, for ./start.sh -f
├── scenarios/             larger demo shopfloors, generated
├── start.sh               sets up the demo from scratch, deletes data
├── contracts/             message format (CloudEvents)
├── infra/rabbitmq/        users and exchange of the broker
├── services/              one folder per service
├── scripts/               tests, demo setup and helpers
└── tools/
    ├── opc-machine-sim/   simulated machines
    ├── shift-sim/         virtual shift
    ├── sim-ctrl/          control simulated machines by hand
    ├── crew-management-cockpit-poc/   crew module
    ├── shopfloor-stream-poc/          simple page for the live stream
    └── admin-panel/       internal page for customers, licences, users and boxes
```

## License

uretOS is meant to be released under the MIT License. The `LICENSE` file has not been added yet; until then, no rights to use the code are granted.
