**English** | [Deutsch](CHANGELOG.de.md)

# Changelog

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow [SemVer](https://semver.org/).

## [Unreleased]

## [0.2.0] – 2026-11-30
### Added
- Hosts synced by NetBox get the tag `netbox` with the date NetBox took them over (set once, never changed; other tags stay).
- Link from Zabbix to NetBox: host macro `{$NETBOX_URL}` with the object link, used by a global URL script in the host context menu (problems, dashboards, maps). Hosts not from NetBox search NetBox by host name via a global fallback macro. New setting *NetBox URL*; the settings page shows the one-time Zabbix setup.

### Changed
- After the update, hosts synced before show *Changes pending* once (tag and link missing). The next sync or daily run adds them; the date is the day of that sync.

## [0.1.1] – 2026-11-30
### Security
- Own host groups and templates on a device/VM now require the permission to change monitoring profiles. Before, anyone who could edit an object could put its host into any Zabbix host group or link any template, i.e. change Zabbix permissions and what runs on the host. The settings page of an object also respects object permission constraints on the Zabbix host row.
- Assigning a Zabbix host no longer marks it as managed by NetBox. Before, a user could assign any Zabbix host (e.g. the Zabbix server itself) to an own object, delete the object, and the daily run disabled the host without any permission check in between. Hosts are now only disabled when NetBox synced them before.
- The *Zabbix* tab checks `view_zabbixhost` itself and takes the host from the plugin's link, not from the custom field `zabbix_hostid`. Before, users without plugin permission could open it by URL, and anyone who could set the custom field via REST API could show the live data of any Zabbix host.
- SNMP communities and passphrases that Zabbix returns in clear text (hosts not managed by NetBox) are masked before they are stored in NetBox. Only macros are kept.
- Changes of an object's Zabbix settings and assignments are recorded as journal entries.

### Fixed
- A Zabbix host with a macro as interface address (e.g. `{$HOST_IP}`) aborted the whole fetch.
- The redirect after an assignment URL-encodes the host ID.

## [0.1.0] – 2026-11-30
### Added
- First release: NetBox devices and VMs are provisioned as Zabbix 7 hosts (NetBox leads).
- Monitoring profiles (host groups, templates, connection type, port, SNMP profile, proxy). They are assigned
  by role and platform and can be overridden per object.
- SNMP profiles (v1/v2c/v3). Secrets are Zabbix user macros only.
- Zabbix catalog: host groups, templates and proxies, read live and cached.
- Sync overview with fetch without writing, change preview, checkbox selection and ignore.
- Orphans page: assign Zabbix hosts to devices/VMs (their current configuration is taken over) or ignore them,
  with suggestions by name or IP.
- Daily run: updates hosts synced before and disables hosts of inactive or deleted objects. It never deletes.
- Zabbix tab with live status (interfaces, maintenance, open problems) and an optional *Zabbix status* column
  in device and VM lists.
- Read-only custom field `zabbix_hostid` on devices and VMs.
- German translation.
