# Estado

**Versión:** 0.4.1, en PR (sin fusionar). La 0.4.0 está en `main`.

## Publicar una versión
Subir `version` en `manifest.json` y añadir su apartado en `CHANGELOG.md`. Al llegar a `main`, `release.yml` pasa las pruebas y crea la etiqueta y la release.

## Comprobado
- 40 pruebas automáticas.
- Gas TUR (`gastur.py`): depende de los atributos de su sensor de precio (`historial`, `iva`, `impuesto_hidrocarburos`, `alquiler_contador_dia`, `factor_conversion`).
- El asistente propone entidades y estancias (`detect.py`); solo con nombres inventados.
- Home Assistant 2026.11.3 de pruebas, con MQTT real y caldera simulada: instalación, estancias, panel, gas, vista de condensación y un cambio confirmado de principio a fin.
- Marcadores sin dato (0.4.1) comprobados en ese Home Assistant.

## Sin comprobar
- Escritura en una caldera real: ni que ebusd acepte `FlowsetHcMax` y `PumpPowerDesired` en el modelo concreto, ni que la caldera los aplique.
- Utilidad de los consejos y de la comparativa de ida con datos reales de varios días.
- La estimación de rendimiento (`calc.efficiency`) es teórica: no se ha contrastado con humos ni con gas medido.
- Aciertos de la detección automática en una instalación real.

## Pendiente
- Primera lectura real con «Leer de la caldera» (sin escritura activada).
- Valorar subir el mínimo de Home Assistant en `hacs.json`.
- Comprobar que `release.yml` publica la v0.4.1 y que HACS la muestra.
