[English](CHANGELOG.md) | **Deutsch**

# Changelog

Format angelehnt an [Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach [SemVer](https://semver.org/lang/de/).

## [Unveröffentlicht]

## [0.1.0] – 2026-11-30
### Neu
- Erstes Release: NetBox-Geräte und VMs werden als Zabbix-7-Hosts angelegt und gepflegt (NetBox ist führend).
- Monitoring-Profile (Hostgruppen, Templates, Verbindungsart, Port, SNMP-Profil, Proxy). Sie werden über Rolle
  und Plattform zugeordnet und lassen sich je Objekt überschreiben.
- SNMP-Profile (v1/v2c/v3). Geheimnisse sind ausschließlich Zabbix-Benutzermakros.
- Zabbix-Katalog: Hostgruppen, Templates und Proxys, live gelesen und gecacht.
- Sync-Übersicht mit Abruf ohne Schreiben, Änderungsvorschau, Checkbox-Auswahl und Ignorieren.
- Orphan-Seite: Zabbix-Hosts Geräten/VMs zuordnen (ihre aktuelle Konfiguration wird übernommen) oder
  ignorieren, mit Vorschlägen nach Name oder IP.
- Tageslauf: aktualisiert bereits synchronisierte Hosts und deaktiviert Hosts inaktiver oder gelöschter
  Objekte. Er löscht nie.
- Reiter *Zabbix* mit Live-Status (Interfaces, Wartung, offene Probleme) und optionale Spalte *Zabbix-Status*
  in den Geräte- und VM-Listen.
- Nur lesbares Custom Field `zabbix_hostid` an Geräten und VMs.
- Deutsche Übersetzung.
