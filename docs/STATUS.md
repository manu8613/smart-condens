# Estado

**Versión:** 0.5.0, en PR (sin fusionar). La 0.4.1 está en `main`.

## Publicar una versión
Subir `version` en `manifest.json` y añadir su apartado en `CHANGELOG.md`. Al llegar a `main`, `release.yml` pasa las pruebas y crea la etiqueta y la release.

## Comprobado
- 63 pruebas automáticas.
- Ajuste del desfase (`offsets.py`): Home Assistant 2026.11.3 de pruebas con una integración `tado` simulada y una válvula Zigbee por MQTT: detección, escritura, vuelta al original y reinicio.
- Parámetros del ajuste elegidos con una simulación sencilla de válvula, radiador y estancia (no se guarda en el repo).
- Gas TUR (`gastur.py`): depende de los atributos de su sensor de precio (`historial`, `iva`, `impuesto_hidrocarburos`, `alquiler_contador_dia`, `factor_conversion`).
- El asistente propone entidades y estancias (`detect.py`); solo con nombres inventados.
- Home Assistant 2026.11.3 de pruebas, con MQTT real y caldera simulada: instalación, estancias, panel, gas, vista de condensación y un cambio confirmado de principio a fin.
- Marcadores sin dato (0.4.1) comprobados en ese Home Assistant.

## Sin comprobar
- Ajuste del desfase con válvulas reales: respuesta de Tado y de las Zigbee, frecuencia con la que informan y si el desfase caliente supera ±5 °C.
- Que `current_temperature` de cada válvula Zigbee incluya su calibración.
- Zonas de Tado con varias válvulas.
- Escritura en una caldera real: ni que ebusd acepte `FlowsetHcMax` y `PumpPowerDesired` en el modelo concreto, ni que la caldera los aplique.
- Utilidad de los consejos y de la comparativa de ida con datos reales de varios días.
- La estimación de rendimiento (`calc.efficiency`) es teórica: no se ha contrastado con humos ni con gas medido.
- Aciertos de la detección automática en una instalación real.

## Pendiente
- Primera lectura real con «Leer de la caldera» (sin escritura activada).
- Valorar subir el mínimo de Home Assistant en `hacs.json`.
- Observar 2-3 días antes de pasar a Automático.
- Comprobar que HACS muestra la versión publicada.
