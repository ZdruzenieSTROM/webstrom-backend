# Runtime and dependency updates

Use Python 3.15 (see `.python-version` and `Pipfile`). Both Docker builds and CI
use the same Python series. PostgreSQL 16.15 is supported and exercised in CI,
alongside SQLite for local development. Install the native `libmagic` and `libpq`
libraries when running outside Docker (for example `brew install libmagic libpq`
on macOS, or `apt-get install libmagic1t64 libpq5` on Debian/Ubuntu).

`Pipfile.lock` is the dependency source of truth. To refresh it and the pip export:

```shell
pipenv lock
pipenv sync --dev
pipenv requirements --dev > requirements.txt
```

To run the suite against a disposable PostgreSQL database, use a role allowed to
create test databases and set the connection variables (never a production database):

```shell
PGHOST=127.0.0.1 PGPORT=5432 PGDATABASE=webstrom_ci PGUSER=postgres \
  pipenv run python manage.py test --settings=webstrom.settings_ci --noinput
```

# Návod na spustenie

Naklonuj si projekt z GitHubu:

```shell
git clone https://github.com/zdruzeniestrom/webstrom-backend
cd webstrom-backend
```

Následne je potrebné si nainštalovať python package, na ktorých závisí naša stránka. To sa dá najľahšie dosiahnuť pomocou nástroja `pipenv`. Ten si môžeme buď nainštalovať pomocou package managera našej distribúcie alebo priamo cez `pip`:

```shell
pip install pipenv
```

Keď už máme `pipenv`, spustíme:

```shell
pipenv sync --dev

pipenv shell
```

V tomto bode stačí už len vytvoriť databázu a spustiť si lokálny server:

```shell
python manage.py restoredb
python manage.py runserver
```

V prípade, že nechceme použiť `pipenv`, môžeme použiť `venv` zo štandardnej knižnice pythonu:

```shell
python -m venv .venv

source .venv/bin/activate

pip install -r requirements.txt

python manage.py restoredb
python manage.py runserver
```

V prípade, že pracujeme na Windowse, musíme si ešte nainštalovať package `python-magic-bin`:

```shell
pip install python-magic-bin
```

V každom prípade by sme mali vytvorené prostredie nastaviť ako python interpreter vo vscode projekte cez `> Python: Select Interpreter`.

# Migrácia starej databázy

Pre načítanie dát zo starej stránky si najrpv potrebuješ stiahnuť starú databázu k sebe. Potom vybrané dáta z nej načítaš pomocou príkazu:

```shell
python manage.py load_db <cesta k databázi>
```

# Deployment networking

Each environment uses its own shared Docker bridge network: `webstrom-test-network`
for test and `webstrom-prod-network` for production.
The backend and frontend deployment workflows both ensure this network exists
before replacing containers. The first deployment creates it; subsequent deployments
reuse it. Neither workflow deletes it. Docker retains it across container replacements
and host restarts. Each environment remains isolated from the other.

The backend listens on `0.0.0.0:8000` inside its container and has the network alias
`backend`. Only `127.0.0.1:8920` (test) or `127.0.0.1:8930` (production) is published
on the host, preserving the existing nginx upstream and access from the old host-networked frontend during migration.
PostgreSQL continues to use the mounted `/var/run/postgresql` Unix socket directory.

For the initial migration, deploy this backend branch before deploying the matching
frontend branch for the same environment. The new frontend connects to
`http://backend:8000` on the shared network. Deploy frontend rollback to host networking before rolling the backend back.
Both deploy workflows remain manual; pushing a branch does not deploy it.

This uses Docker's [user-defined bridge networking](https://docs.docker.com/engine/network/drivers/bridge/)
and [localhost port publishing](https://docs.docker.com/engine/network/port-publishing/).
Keeping nginx on the host avoids changing the shared server's proxy and TLS setup.

# Deployment migrations

Both manual deploy workflows run `python manage.py migrate --noinput` in a temporary
container using the newly built backend image and the selected environment's database
settings before replacing the running backend and static containers. If migration
fails, the deploy action fails and the existing containers remain running. Database
changes already applied by migrations are not automatically rolled back.
The migration container joins the environment's shared Docker bridge without
publishing ports or claiming the `backend` network alias. PostgreSQL is accessed
through the mounted Unix socket. The shared bridge is created if needed before
migrations run.
The separate manual migration workflows have been removed.

To test a deployment change, run **Deploy Test Environment** in GitHub Actions and
select the change's branch in **Use workflow from** before running the workflow.
