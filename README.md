**English** | [Deutsch](README.de.md)

# NetBox Zabbix

NetBox plugin that provisions NetBox **devices and virtual machines as hosts in Zabbix 7**. NetBox leads:
host groups, templates, the connection type (Zabbix agent, SNMP, IPMI, JMX) and the SNMP access are maintained
in NetBox and applied completely on every sync. The Zabbix host ID is stored on the object, and the Zabbix
status is read back live.

## Features

- **Monitoring profiles**: host groups, templates, connection type, port, SNMP profile and an optional proxy.
  They are assigned by device role and platform; the matching profile with the highest weight wins, and a
  profile without roles and platforms matches everything.
- **Per-object overrides**: each device/VM can use another profile or its own host groups, templates,
  connection type, port and SNMP profile (*Configure* in the Zabbix panel).
- **SNMP profiles** (v1, v2c, v3): community and v3 passphrases are **Zabbix user macros only**
  (e.g. `{$SNMP_COMMUNITY}`). The secrets themselves stay in Zabbix; plain text values are rejected.
- **Zabbix catalog**: host groups, templates and proxies are read live from Zabbix (cached) and offered as
  choices in the forms.
- **Sync overview** works like the other plugins:
  - *Fetch from Zabbix* reads all hosts and writes nothing.
  - The *Pending changes* column shows the change preview.
  - Selected rows are written with *Sync selected*; rows can be ignored.
- **Orphans**: Zabbix hosts without a NetBox object.
  - They can be *assigned* to a device/VM or *ignored*.
  - Matches by unique name or primary IP are suggested.
  - On assignment, the host's current groups, templates and connection type are taken over as the object's
    overrides, so the first sync does not break existing monitoring.
- **Daily run** (system job):
  - It fetches, then updates linked hosts that were synced manually before.
  - Hosts of objects that are no longer *active* are **disabled**, and so are hosts whose NetBox object was
    deleted. Hosts are never deleted.
  - New hosts are only created by a manual sync.
- **Live status**:
  - The *Zabbix* tab on devices/VMs shows availability per interface, maintenance and open problems.
  - Device and VM lists offer an optional *Zabbix status* column (online/offline/unknown/disabled), filled by
    one cached API call per page.
- The custom field `zabbix_hostid` (read-only) on devices and VMs makes the link visible and filterable.

What is written to Zabbix:
- The visible name and the status (enabled if the NetBox object is *active*).
- Host groups and templates. Removed templates are *unlinked*, not cleared, so collected data stays.
- The main interface of the connection type (primary IP, port, SNMP details), changed in place.
- The proxy, if the profile sets one.
- The tag `netbox` with the date NetBox took the host over (set once, never changed). Other tags of the host stay.
- The host macro `{$NETBOX_URL}` with the link to the NetBox object (if a NetBox URL is set). Other host macros stay.

The technical host name is only set when the host is created, because active agents depend on it.

## Requirements

- NetBox ≥ 4.7
- Zabbix 7.0 or newer (JSON-RPC API with API token)
- A Zabbix API token of a user with write permission on the host groups you use. Give this user **only** the host
  groups NetBox manages (Zabbix user role and user group permissions), not *Super admin*: the plugin can only
  change what the token may change, and hosts outside these groups do not even appear on the orphans page.

## Installation

The plugin is not published on PyPI. Install it from the GitHub release archive. This works without `git`,
also in the netbox-docker image. Replace `v0.2.0` with the [release](https://github.com/carstenviell/netbox-zabbix/releases) you want.

**NetBox installed from source (systemd):**

```bash
sudo /opt/netbox/venv/bin/pip install https://github.com/carstenviell/netbox-zabbix/archive/refs/tags/v0.2.0.tar.gz

# keep the plugin when NetBox is upgraded (upgrade.sh reinstalls local_requirements.txt)
echo "https://github.com/carstenviell/netbox-zabbix/archive/refs/tags/v0.2.0.tar.gz" | sudo tee -a /opt/netbox/local_requirements.txt
```

**netbox-docker:** add to `plugin_requirements.txt`

```text
https://github.com/carstenviell/netbox-zabbix/archive/refs/tags/v0.2.0.tar.gz
```

and to `Dockerfile-Plugins` (build `netbox`, `netbox-worker` and `netbox-housekeeping` from it via `docker-compose.override.yml`):

```dockerfile
FROM netboxcommunity/netbox:v4.7
COPY ./plugin_requirements.txt /opt/netbox/
RUN /usr/local/bin/uv pip install -r /opt/netbox/plugin_requirements.txt
```

Enable the plugin in `configuration.py` (Docker: `configuration/plugins.py`):

```python
PLUGINS = [
    # ...
    'netbox_zabbix',
]
```

Apply the migrations and restart **both** services:

```bash
cd /opt/netbox/netbox
sudo /opt/netbox/venv/bin/python manage.py migrate
sudo systemctl restart netbox netbox-rq
```

Docker: `docker compose build --no-cache && docker compose up -d`. Migrations run automatically at start.

## Configuration

1. In Zabbix, create an API token (*Users → API tokens*).
2. Put the token into an environment variable of the NetBox **and** worker processes. The variable name must
   start with `ZABBIX_`; the default is `ZABBIX_API_TOKEN`.
   - systemd: `Environment=` in both units.
   - Docker: `env/netbox.env`.

   The token is never stored in the database.
3. In *Plugins → Zabbix → Zabbix settings* (superusers only):
   - Set the frontend URL, e.g. `https://zabbix.example.local`, without `/api_jsonrpc.php`. Only `https://` is
     allowed.
   - Optionally set a CA bundle.
   - Click *Test connection*.
4. Create SNMP profiles and monitoring profiles. *Zabbix catalog* lists the available host groups, templates
   and proxies.

`PLUGINS_CONFIG` (optional):

```python
PLUGINS_CONFIG = {
    'netbox_zabbix': {
        'sync_interval_min': 1440,     # daily run
        'status_cache_seconds': 60,    # live status (tab, list column)
        'catalog_cache_seconds': 300,  # host groups, templates, proxies
    },
}
```

### Link in Zabbix

Every synced host gets the host macro `{$NETBOX_URL}`. To open the NetBox object from the host menu in Zabbix
(problems, dashboard widgets such as *Current problems*, maps), set the *NetBox URL* in the plugin settings and
create once in Zabbix (as Super admin; the plugin token needs no extra permission):

1. *Alerts → Scripts → Create script*: name `NetBox`, scope *Manual host action*, type *URL*,
   URL `{$NETBOX_URL}{HOST.HOST}`, *Open in new window*.
2. *Administration → Macros*: global macro `{$NETBOX_URL}` = `https://<your-netbox>/plugins/zabbix/goto/?q=`.

NetBox hosts override the global macro with the direct link (the appended host name is an ignored query
parameter). For all other hosts the menu entry opens the NetBox device/VM with a matching name (case and separators are ignored, `Zabbix server` = `zabbix-server`; an FQDN also matches its short name). With no or several matches it opens the NetBox search. The settings page shows the
exact values.

## Usage

1. Open *Sync overview* and click *Fetch from Zabbix*. NetBox objects that are *active*, have a primary IP and
   match a monitoring profile appear as *New*. Linked hosts with differences appear as *Changes pending*.
2. Check *Zabbix orphans*. Accept the suggestions or assign hosts that already exist in Zabbix, so that no
   duplicate host is created. Objects with a pending suggestion are not created.
3. Select rows in the sync overview and click *Sync selected*.
4. From then on, the daily run keeps these hosts up to date.

On a device/VM, the Zabbix panel shows the effective profile, host groups and templates, plus the *Configure*
and *Sync now* buttons. The *Zabbix* tab shows the live status. Enable the *Zabbix status* column in the device
or VM list via *Configure Table*.

## Permissions

| Action | Permission |
|---|---|
| View sync overview, orphans, panel, tab | `netbox_zabbix.view_zabbixhost` |
| Fetch, sync, assign, ignore, configure an object | `netbox_zabbix.change_zabbixhost` **and** `change` on the device/VM |
| Own host groups/templates on an object | additionally `netbox_zabbix.change_monitoringprofile` |
| Manage profiles | `view/add/change/delete` on `monitoringprofile` / `snmpprofile` |
| Zabbix settings | superuser |

Manual syncs check the user's permission on every touched object. The daily run only updates hosts that were
synced manually before, and only disables hosts of deleted objects that NetBox synced before.

Host groups and templates decide Zabbix permissions and what runs on a host. Treat the permission to change
monitoring profiles like Zabbix administration. Changes to an object's Zabbix settings and assignments are
recorded as journal entries on the object.

## Language

Interface texts are English with a shipped German translation. NetBox picks the language from the user
setting or the browser.

## Upgrade

Install the new release archive (see Installation), run `manage.py migrate` and restart NetBox and the
worker. Read the [CHANGELOG](CHANGELOG.md) first.

## License

[Apache-2.0](LICENSE)
