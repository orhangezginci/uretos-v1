# uretOS - The Manufacturing Operating System

> uretOS is an open, event-driven platform designed to connect machines, processes, and production data in modern manufacturing environments. It serves as a modular runtime for production, enabling real-time monitoring and paving the way for AI-assisted analysis and optimization.

## Table of Contents

- [Features](#features)
- [Architecture](#architecture)
- [Project Structure](#project-structure)
- [Getting Started](#getting-started)
    - [Prerequisites](#prerequisites)
    - [Installation](#installation)
    - [Running the Project](#running-the-project)
    - [Accessing Services](#accessing-services)
- [Key Technologies](#key-technologies)
- [Contributing](#contributing)
- [License](#license)

## Features

*   **Hyper-decoupled Microservices:** Independent services with no shared runtime libraries, prioritizing duplication over tight coupling.
*   **Event-Driven Communication:** All inter-service communication is handled via RabbitMQ, ensuring a robust and scalable event-driven architecture.
*   **CQRS per Domain:** Each domain with database access utilizes separate command (write) and query (read) services. Read services are generically fed by GraphQL for flexible data retrieval.
*   **Multi-tenant SaaS:** Supports multiple user levels, including `super_admin` for provisioning and per-tenant users (`admin`, `operator`, etc.), with isolated database containers for each tenant.
*   **Real-time Data Monitoring:** Connects and monitors shopfloor data in real-time.
*   **Scalable Data Storage:** Leverages TimescaleDB for efficient storage and querying of time-series manufacturing data.

## Architecture

uretOS is built on a microservices architecture, orchestrated with Docker Compose. Key components include:

*   **RabbitMQ:** The central message broker for all inter-service event communication.
*   **PostgreSQL (System DB):** Stores system-level and tenant metadata.
*   **TimescaleDB:** An extension for PostgreSQL, optimized for time-series data from machines and processes.
*   **API Gateway (Traefik & Gateway-API):** Handles external requests, routing them to the appropriate backend services and managing load balancing.
*   **Domain Services:**
    *   `Tenant Services`: Manage tenant provisioning, commands, and queries.
    *   `Connector Box Services`: Handle commands and queries related to connector boxes.
    *   `Machine Services`: Manage machine registration, commands, and queries.
    *   `Timescale Services`: Dedicated services for writing and querying time-series data.
    *   `Shopfloor BFF API`: Backend-for-frontend API for shopfloor interactions.
*   **OPC-UA Machine Simulators:** Tools for simulating industrial machines (lathes, mills) generating data for the system.

Communication between services is strictly event-driven through RabbitMQ, ensuring high decoupling and resilience.

## Project Structure

```
.
├── contracts/                        # CloudEvent definitions
├── infra/                            # Infrastructure configurations (RabbitMQ, etc.)
├── scripts/                          # Various utility scripts (e2e tests, provisioning)
├── services/                         # Core microservices (Python-based)
│   ├── connector-box-command-service/
│   ├── connector-box-poller/
│   ├── ... (other services)
├── tools/                            # Development and simulation tools
│   ├── opc-machine-sim/              # OPC-UA machine simulators
│   ├── connector-box-simulator/
│   ├── ... (other tools)
├── docker-compose.yml                # uretOS itself: services, databases, message broker
├── connector-box.yaml                # Connector box at the customer, one per box
├── shopfloor.yaml                    # Virtual shopfloor (demo): machine simulators and demo boxes
└── README.md
```

## Getting Started

These instructions will get you a copy of the project up and running on your local machine for development and testing purposes.

### Prerequisites

*   [Docker](https://docs.docker.com/get-docker/)
*   [Docker Compose](https://docs.docker.com/compose/install/)

### Installation

1.  **Clone the repository:**
    ```bash
    git clone https://github.com/your-org/uretos.git
    cd uretos
    ```

2.  **Ensure `tenant-net` network exists:**
    The project uses an external Docker network `uretos-tenant-net`. If it doesn't exist, create it:
    ```bash
    docker network create uretos-tenant-net || true
    ```
    (The `|| true` prevents the command from failing if the network already exists.)

### Running the Project

1.  **Start uretOS:**
    ```bash
    docker compose up -d
    ```
    This command will build (if necessary) and start all services defined in `docker-compose.yml` in detached mode. It contains no simulators and no connector boxes.

    **Virtual shopfloor (demo, optional):** its own Compose project, connected to uretOS only through the gateway.
    ```bash
    docker compose -f shopfloor.yaml up -d
    ```
    `./start.sh` sets up everything from scratch, including the demo customer. It deletes all existing data of that customer.

    **Real connector box:** runs on the box in the shopfloor network. The box must already be registered in uretOS.
    ```bash
    BOX_HARDWARE_ID=<box id> GATEWAY_URL=http://<uretos-server>:8080 docker compose -f connector-box.yaml up -d
    ```

2.  **Monitor logs (optional):**
    To view the combined logs of all running services:
    ```bash
    docker compose logs -f
    ```

3.  **Stop the project:**
    ```bash
    docker compose -f shopfloor.yaml down   # only if the virtual shopfloor is running
    docker compose down
    ```

### Accessing Services

*   **Traefik Dashboard:** `http://localhost:8090/api`
*   **RabbitMQ Management UI:** `http://localhost:15672` (login with `guest`/`guest` or `uretos`/`uretos_dev_pass` for admin)
*   **Gateway API:** `http://localhost:8080` (or `http://localhost:8888` via Traefik for `shopfloor-bff-api`)

    *   For `shopfloor-bff-api` endpoints via Traefik: `http://localhost:8888/api/v1/shopfloor/...`

## Key Technologies

*   **Python 3.11+**
*   **Docker & Docker Compose**
*   **RabbitMQ** (Message Broker)
*   **PostgreSQL** (Relational Database)
*   **TimescaleDB** (Time-Series Database)
*   **Traefik** (Edge Router / Reverse Proxy)
*   **FastAPI** (Likely used for Python services, given the microservice pattern and `requirements.txt` for services)
*   **SQLAlchemy / psycopg2** (Database ORM/driver for Python services)
*   **CloudEvents** (Event format, based on `cloudevent-v1.0.json` files)

## Contributing

We welcome contributions! Please see our `CONTRIBUTING.md` (to be created) for details on how to get started.

## License

This project is licensed under the [MIT License](LICENSE) - see the `LICENSE` file (to be created) for details.
