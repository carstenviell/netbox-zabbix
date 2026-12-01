[English](README.md) | **Deutsch**

# NetBox Zabbix

NetBox-Plugin, das NetBox-**Geräte und virtuelle Maschinen als Hosts in Zabbix 7** anlegt und pflegt. NetBox
ist führend: Hostgruppen, Templates, die Verbindungsart (Zabbix-Agent, SNMP, IPMI, JMX) und der SNMP-Zugang
werden in NetBox gepflegt und bei jedem Abgleich vollständig angewendet. Die Zabbix-Host-ID steht am Objekt,
und der Zabbix-Status wird live zurückgelesen.

## Funktionen

- **Monitoring-Profile**: Hostgruppen, Templates, Verbindungsart, Port, SNMP-Profil und optional ein Proxy.
  Die Zuordnung erfolgt über Geräterolle und Plattform; von den passenden Profilen gewinnt das mit der höchsten
  Gewichtung, und ein Profil ohne Rollen und Plattformen passt auf alles.
- **Abweichungen je Objekt**: Jedes Gerät bzw. jede VM kann ein anderes Profil oder eigene Hostgruppen,
  Templates, Verbindungsart, Port und SNMP-Profil nutzen (*Konfigurieren* im Zabbix-Panel).
- **SNMP-Profile** (v1, v2c, v3): Community und v3-Passphrasen sind **ausschließlich Zabbix-Benutzermakros**
  (z. B. `{$SNMP_COMMUNITY}`). Die Geheimnisse selbst bleiben in Zabbix; Klartext wird abgewiesen.
- **Zabbix-Katalog**: Hostgruppen, Templates und Proxys werden live aus Zabbix gelesen (mit Cache) und in den
  Formularen zur Auswahl angeboten.
- **Sync-Übersicht** wie bei den anderen Plugins:
  - *Aus Zabbix abrufen* liest alle Hosts und schreibt nichts.
  - Die Spalte *Ausstehende Änderungen* zeigt die Änderungsvorschau.
  - Ausgewählte Zeilen schreibt *Ausgewählte synchronisieren*; Zeilen lassen sich ignorieren.
- **Orphans**: Zabbix-Hosts ohne NetBox-Objekt.
  - Sie lassen sich einem Gerät bzw. einer VM *zuordnen* oder *ignorieren*.
  - Treffer über eindeutigen Namen oder primäre IP werden vorgeschlagen.
  - Beim Zuordnen werden die aktuellen Gruppen, Templates und die Verbindungsart des Hosts als Abweichungen
    des Objekts übernommen, damit der erste Abgleich das bestehende Monitoring nicht zerstört.
- **Tageslauf** (System-Job):
  - Er ruft ab und aktualisiert danach verknüpfte Hosts, die schon einmal manuell synchronisiert wurden.
  - Hosts von Objekten, die nicht mehr *aktiv* sind, werden **deaktiviert**, ebenso Hosts gelöschter
    NetBox-Objekte. Hosts werden nie gelöscht.
  - Neue Hosts entstehen nur durch einen manuellen Abgleich.
- **Live-Status**:
  - Der Reiter *Zabbix* an Geräten/VMs zeigt die Verfügbarkeit je Interface, die Wartung und offene Probleme.
  - Geräte- und VM-Listen bieten eine optionale Spalte *Zabbix-Status* (online/offline/unbekannt/deaktiviert).
    Sie wird mit einem gecachten API-Aufruf pro Seite gefüllt.
- Das Custom Field `zabbix_hostid` (nur lesbar) an Geräten und VMs macht die Verknüpfung sichtbar und
  filterbar.

Was nach Zabbix geschrieben wird:
- Der sichtbare Name und der Status (aktiviert, wenn das NetBox-Objekt *aktiv* ist).
- Hostgruppen und Templates. Entfernte Templates werden nur *unlinked*, nicht gecleart, sodass die
  gesammelten Daten erhalten bleiben.
- Das Haupt-Interface der Verbindungsart (primäre IP, Port, SNMP-Details), direkt geändert.
- Der Proxy, falls das Profil einen setzt.
- Das Tag `netbox` mit dem Datum, an dem NetBox den Host übernommen hat (einmal gesetzt, nie geändert). Andere Tags des Hosts bleiben.
- Das Host-Makro `{$NETBOX_URL}` mit dem Link zum NetBox-Objekt (wenn eine NetBox-URL gesetzt ist). Andere Host-Makros bleiben.

Den technischen Hostnamen setzt das Plugin nur beim Anlegen, weil aktive Agenten davon abhängen.

## Voraussetzungen

- NetBox ≥ 4.7
- Zabbix 7.0 oder neuer (JSON-RPC-API mit API-Token)
- Ein Zabbix-API-Token eines Benutzers mit Schreibrecht auf die verwendeten Hostgruppen. Diesem Benutzer **nur**
  die Hostgruppen geben, die NetBox verwaltet (Zabbix-Benutzerrolle und Rechte der Benutzergruppe), nicht
  *Super admin*: Das Plugin kann nur ändern, was das Token darf, und Hosts außerhalb dieser Gruppen erscheinen
  gar nicht erst auf der Orphan-Seite.

## Installation

Das Plugin liegt nicht auf PyPI. Die Installation erfolgt aus dem GitHub-Release-Archiv. Das funktioniert ohne
`git`, auch im netbox-docker-Image. `v0.2.0` durch das gewünschte [Release](https://github.com/carstenviell/netbox-zabbix/releases) ersetzen.

**NetBox aus dem Quellcode (systemd):**

```bash
sudo /opt/netbox/venv/bin/pip install https://github.com/carstenviell/netbox-zabbix/archive/refs/tags/v0.2.0.tar.gz

# Plugin bei NetBox-Upgrades behalten (upgrade.sh installiert local_requirements.txt neu)
echo "https://github.com/carstenviell/netbox-zabbix/archive/refs/tags/v0.2.0.tar.gz" | sudo tee -a /opt/netbox/local_requirements.txt
```

**netbox-docker:** in `plugin_requirements.txt` eintragen

```text
https://github.com/carstenviell/netbox-zabbix/archive/refs/tags/v0.2.0.tar.gz
```

und in `Dockerfile-Plugins` (daraus `netbox`, `netbox-worker` und `netbox-housekeeping` per `docker-compose.override.yml` bauen):

```dockerfile
FROM netboxcommunity/netbox:v4.7
COPY ./plugin_requirements.txt /opt/netbox/
RUN /usr/local/bin/uv pip install -r /opt/netbox/plugin_requirements.txt
```

Plugin in `configuration.py` aktivieren (Docker: `configuration/plugins.py`):

```python
PLUGINS = [
    # ...
    'netbox_zabbix',
]
```

Migrationen ausführen und **beide** Dienste neu starten:

```bash
cd /opt/netbox/netbox
sudo /opt/netbox/venv/bin/python manage.py migrate
sudo systemctl restart netbox netbox-rq
```

Docker: `docker compose build --no-cache && docker compose up -d`. Die Migrationen laufen beim Start
automatisch.

## Konfiguration

1. In Zabbix ein API-Token anlegen (*Benutzer → API-Token*).
2. Das Token in eine Umgebungsvariable der NetBox- **und** Worker-Prozesse eintragen. Der Variablenname muss
   mit `ZABBIX_` beginnen; Standard ist `ZABBIX_API_TOKEN`.
   - systemd: `Environment=` in beiden Units.
   - Docker: `env/netbox.env`.

   Das Token wird nie in der Datenbank gespeichert.
3. Unter *Plugins → Zabbix → Zabbix-Einstellungen* (nur Superuser):
   - Die Frontend-URL setzen, z. B. `https://zabbix.example.local`, ohne `/api_jsonrpc.php`. Nur `https://` ist
     erlaubt.
   - Optional ein CA-Bundle angeben.
   - *Verbindung testen* klicken.
4. SNMP-Profile und Monitoring-Profile anlegen. Der *Zabbix-Katalog* listet die verfügbaren Hostgruppen,
   Templates und Proxys.

`PLUGINS_CONFIG` (optional):

```python
PLUGINS_CONFIG = {
    'netbox_zabbix': {
        'sync_interval_min': 1440,     # Tageslauf
        'status_cache_seconds': 60,    # Live-Status (Reiter, Listenspalte)
        'catalog_cache_seconds': 300,  # Hostgruppen, Templates, Proxys
    },
}
```

### Link in Zabbix

Jeder synchronisierte Host erhält das Host-Makro `{$NETBOX_URL}`. Damit sich das NetBox-Objekt aus dem
Host-Menü in Zabbix öffnen lässt (Probleme, Dashboard-Widgets wie *Current problems*, Karten), die *NetBox-URL*
in den Plugin-Einstellungen setzen und einmalig in Zabbix anlegen (als Super admin; das Plugin-Token braucht
dafür keine zusätzlichen Rechte):

1. *Alerts → Scripts → Create script*: Name `NetBox`, Bereich *Manual host action*, Typ *URL*,
   URL `{$NETBOX_URL}{HOST.HOST}`, *Open in new window*.
2. *Administration → Macros*: globales Makro `{$NETBOX_URL}` = `https://<ihre-netbox>/plugins/zabbix/goto/?q=`.

NetBox-Hosts überschreiben das globale Makro mit dem Direktlink (der angehängte Hostname ist ein ignorierter
Query-Parameter). Bei allen anderen Hosts öffnet der Menüeintrag das NetBox-Gerät bzw. die VM mit passendem Namen (Groß-/Kleinschreibung und Trennzeichen zählen nicht, `Zabbix server` = `zabbix-server`; ein FQDN passt auch zum Kurznamen). Bei keinem oder mehreren Treffern öffnet sich die NetBox-Suche. Die
Einstellungsseite zeigt die exakten Werte.

## Benutzung

1. *Sync-Übersicht* öffnen und *Aus Zabbix abrufen* klicken. NetBox-Objekte, die *aktiv* sind, eine primäre
   IP haben und zu einem Monitoring-Profil passen, erscheinen als *Neu*. Verknüpfte Hosts mit Abweichungen
   erscheinen als *Änderungen ausstehend*.
2. *Zabbix-Orphans* prüfen. Vorschläge übernehmen oder bereits in Zabbix vorhandene Hosts zuordnen, damit kein
   doppelter Host entsteht. Objekte mit offenem Vorschlag werden nicht angelegt.
3. In der Sync-Übersicht Zeilen auswählen und *Ausgewählte synchronisieren* klicken.
4. Ab dann hält der Tageslauf diese Hosts aktuell.

Am Gerät bzw. an der VM zeigt das Zabbix-Panel das wirksame Profil, die Hostgruppen und Templates sowie die
Buttons *Konfigurieren* und *Jetzt synchronisieren*. Der Reiter *Zabbix* zeigt den Live-Status. Die Spalte
*Zabbix-Status* lässt sich in der Geräte- bzw. VM-Liste über *Tabelle konfigurieren* einblenden.

## Berechtigungen

| Aktion | Berechtigung |
|---|---|
| Sync-Übersicht, Orphans, Panel, Reiter ansehen | `netbox_zabbix.view_zabbixhost` |
| Abrufen, synchronisieren, zuordnen, ignorieren, Objekt konfigurieren | `netbox_zabbix.change_zabbixhost` **und** `change` am Gerät bzw. an der VM |
| Eigene Hostgruppen/Templates an einem Objekt | zusätzlich `netbox_zabbix.change_monitoringprofile` |
| Profile verwalten | `view/add/change/delete` auf `monitoringprofile` / `snmpprofile` |
| Zabbix-Einstellungen | Superuser |

Manuelle Abgleiche prüfen die Rechte des Benutzers an jedem berührten Objekt. Der Tageslauf aktualisiert nur
Hosts, die vorher schon einmal manuell synchronisiert wurden, und deaktiviert nur Hosts gelöschter Objekte,
die NetBox vorher synchronisiert hat.

Hostgruppen und Templates entscheiden über Zabbix-Rechte und darüber, was auf einem Host läuft. Das Recht,
Monitoring-Profile zu ändern, ist daher wie Zabbix-Administration zu behandeln. Änderungen an den
Zabbix-Einstellungen eines Objekts und Zuordnungen werden als Journal-Einträge am Objekt festgehalten.

## Sprache

Die Oberflächentexte sind englisch, eine deutsche Übersetzung wird mitgeliefert. NetBox wählt die Sprache
nach der Benutzereinstellung bzw. dem Browser.

## Upgrade

Das neue Release-Archiv installieren (siehe Installation), `manage.py migrate` ausführen und NetBox sowie den
Worker neu starten. Vorher das [CHANGELOG](CHANGELOG.de.md) lesen.

## Lizenz

[Apache-2.0](LICENSE)
