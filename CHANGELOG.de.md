[English](CHANGELOG.md) | **Deutsch**

# Changelog

Format angelehnt an [Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach [SemVer](https://semver.org/lang/de/).

## [Unveröffentlicht]

## [0.3.0] – 2026-12-01
### Geändert
- Der NetBox-Link für Hosts, die nicht aus NetBox stammen, braucht keinen exakten Namen mehr: Die neue Seite `/plugins/zabbix/goto/?q=<host>` vergleicht Namen ohne Groß-/Kleinschreibung und ohne Trennzeichen (`Zabbix server` = `zabbix-server`), ein FQDN passt auch zum Kurznamen (`srv01.example.com` = `srv01`). Bei genau einem Treffer öffnet sich das Objekt, sonst wie bisher die NetBox-Suche. Das globale Zabbix-Makro `{$NETBOX_URL}` einmalig auf `https://<ihre-netbox>/plugins/zabbix/goto/?q=` umstellen (steht auf der Einstellungsseite).
- Orphan-Vorschläge nach Namen nutzen denselben Vergleich, dadurch erhalten mehr Zabbix-Hosts einen Vorschlag.

### Behoben
- Das Zuordnen eines Zabbix-Hosts ohne Interface und ohne Templates ließ den ersten Sync scheitern (z. B. „a host interface of type SNMP is required“), und es wurde keine IP gesetzt: Die leere Template-Liste kam aus dem Monitoring-Profil, die Verbindungsart war aber fest auf „nur aktiver Agent“ gesetzt. Ein solcher Host übernimmt jetzt auch die Verbindungsart aus dem Profil, der Sync legt also das Interface mit der NetBox-IP an. Hosts ohne Interface, aber mit Templates bleiben „nur aktiver Agent“.
- Der Sync eines bestehenden Hosts legt das Interface jetzt an bzw. ändert es, bevor Templates verknüpft werden. Vorher lehnte Zabbix Templates ab, die eine noch fehlende Interface-Art brauchen (z. B. SNMP).

## [0.2.0] – 2026-11-30
### Neu
- Von NetBox synchronisierte Hosts erhalten das Tag `netbox` mit dem Datum der Übernahme durch NetBox (einmal gesetzt, nie geändert; andere Tags bleiben).
- Link von Zabbix nach NetBox: Host-Makro `{$NETBOX_URL}` mit dem Objekt-Link, genutzt von einem globalen URL-Skript im Host-Kontextmenü (Probleme, Dashboards, Karten). Hosts, die nicht aus NetBox stammen, suchen über ein globales Ersatz-Makro in NetBox nach dem Hostnamen. Neue Einstellung *NetBox-URL*; die Einstellungsseite zeigt die einmalige Einrichtung in Zabbix.

### Geändert
- Nach dem Update erscheinen bereits synchronisierte Hosts einmal als *Änderungen ausstehend* (Tag und Link fehlen). Der nächste Sync bzw. Tageslauf ergänzt sie; das Datum ist der Tag dieses Syncs.

## [0.1.1] – 2026-11-30
### Sicherheit
- Eigene Hostgruppen und Templates an einem Gerät bzw. einer VM erfordern jetzt das Recht, Monitoring-Profile zu ändern. Vorher konnte jeder, der ein Objekt bearbeiten durfte, dessen Host in beliebige Zabbix-Hostgruppen legen oder beliebige Templates verknüpfen und damit Zabbix-Rechte und das, was auf dem Host läuft, ändern. Die Einstellungsseite eines Objekts beachtet außerdem Einschränkungen (Constraints) der Rechte auf die Zabbix-Host-Zeile.
- Das Zuordnen eines Zabbix-Hosts markiert ihn nicht mehr als von NetBox verwaltet. Vorher konnte ein Benutzer einen beliebigen Zabbix-Host (z. B. den Zabbix-Server selbst) einem eigenen Objekt zuordnen und das Objekt löschen; der Tageslauf deaktivierte den Host dann ohne jede Rechteprüfung. Hosts werden jetzt nur deaktiviert, wenn NetBox sie vorher synchronisiert hat.
- Der Reiter *Zabbix* prüft `view_zabbixhost` selbst und nimmt den Host aus der Verknüpfung des Plugins, nicht aus dem Custom Field `zabbix_hostid`. Vorher ließ er sich ohne Plugin-Recht per URL öffnen, und wer das Custom Field per REST-API setzen durfte, konnte die Live-Daten beliebiger Zabbix-Hosts anzeigen.
- SNMP-Communities und -Passphrasen, die Zabbix im Klartext liefert (Hosts, die NetBox nicht verwaltet), werden vor dem Speichern in NetBox maskiert. Nur Makros bleiben erhalten.
- Änderungen an den Zabbix-Einstellungen eines Objekts und Zuordnungen werden als Journal-Einträge festgehalten.

### Behoben
- Ein Zabbix-Host mit einem Makro als Interface-Adresse (z. B. `{$HOST_IP}`) brach den gesamten Abruf ab.
- Die Weiterleitung nach dem Zuordnen kodiert die Host-ID in der URL.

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
