**English** | [Deutsch](CHANGELOG.de.md)

# Changelog

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow [SemVer](https://semver.org/).

## [Unreleased]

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
