# Wetter in Falun

Vorhersage für Falun (Schweden), 1. bis 10. Januar 2027. Kombiniert mehrere Wettermodelle und Ensembles,
geeicht an Messwerten der SMHI-Station Falun-Lugnet.

- `update.py` holt die Daten und rechnet die Vorhersage (nur Python-Standardbibliothek)
- `index.html` zeigt das Ergebnis
- `/s/` ist die Mini-Version (unter 1 KB), `/s/sms.txt` derselbe Inhalt in höchstens 160 Zeichen
- `python3 server.py` startet alles lokal unter http://localhost:8765
- GitHub Actions rechnet bis 12. Januar alle 3 Stunden neu und veröffentlicht auf GitHub Pages

Daten: [Open-Meteo](https://open-meteo.com/) (CC BY 4.0, nicht kommerzielle Nutzung), SMHI, MET Norway, NOAA CPC, Natural Earth.
Private Auswertung, keine amtliche Vorhersage.
