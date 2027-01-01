# Estado

**Versión:** 0.10.2, en `main` (sondeo a medida; `--pollinterval=3600`; tope real de ida medido; bomba por código con `PumpspeedDesired`; marcadores de bomba y potencia; sin falsas alarmas de comunicación; vigilante «Caldera sin demanda»). Release publicada con la versión de `manifest.json`.

## Publicar una versión
Subir `version` en `manifest.json` y añadir su apartado en `CHANGELOG.md`. Al llegar a `main`, `release.yml` pasa las pruebas y crea la etiqueta y la release.

## Comprobado
- 191 pruebas automáticas; todas pasan con Home Assistant 2026.10.4 (Python 3.14). Con Home Assistant 2026.2.3 fallan las de integración que cargan el panel (`frontend.async_panel_exists` no existe ahí). La CI del repo las ejecuta todas.
- Sondeo a medida (0.9.0): pruebas de qué pide y cuándo, freno, contadores en curso, solo `get` con carga vacía (comprobado leyendo el código del módulo) y una lectura de principio a fin con MQTT y un ebusd simulado.
- Diagnóstico real de una instalación (16/12/2026, 70 min de registro): con `--pollinterval=30` por Wi-Fi, 10 lecturas correctas y 117 fallidas, 122 «arbitration won in invalid state»; el regulador lee él solo cada 2-4 min la mayoría de datos (ver `docs/ebusd.md`).
- Ajuste del desfase (`offsets.py`): Home Assistant 2026.11.3 de pruebas con una integración `tado` simulada y una válvula Zigbee por MQTT: detección, escritura, vuelta al original y reinicio.
- Parámetros del ajuste elegidos con una simulación sencilla de válvula, radiador y estancia (no se guarda en el repo).
- Gas TUR (`gastur.py`): depende de los atributos de su sensor de precio (`historial`, `iva`, `impuesto_hidrocarburos`, `alquiler_contador_dia`, `factor_conversion`).
- El asistente propone entidades y estancias (`detect.py`); solo con nombres inventados.
- Home Assistant 2026.11.3 de pruebas, con MQTT real y caldera simulada: instalación, estancias, panel, gas, vista de condensación y un cambio confirmado de principio a fin.
- Marcadores sin dato (0.4.1) comprobados en ese Home Assistant.

## Sin comprobar
- «Caldera sin demanda» probado en la instalación real el 22/12: tras reiniciar el receptor el Tado pasó a 0 °C en 2 min y la llama se apagó. El fallo del enchufe lento (0.10.0) queda corregido en 0.10.1; comprobado: 13 reinicios seguidos confirmados entre el 24/12 y el 01/01.
- 0.10.2 (espera a datos nuevos de las estancias; tope medido solo si se mantiene 90 s): sin comprobar en la instalación real.
- Qué limita a 55 °C la caldera real con d.71 = 75 (lectura de ebusd sin confirmar en la propia caldera). `FlowSetPotmeter` da 49,25: no coincide, se muestra sin usar. `PumpspeedDesired` da 5 = 100 % (código del manual de instalación de su modelo, VMW ES 306/5-5); la velocidad real (`WPPWMPower`, d.15) marca 70 % en calefacción, sin explicar.
- Escritura de `PumpspeedDesired` en una caldera real (códigos 0-5 según el manual; sin probar el `set`).
- Sondeo a medida con una caldera real: cuántas preguntas se contestan por Wi-Fi, si `Statenumber` y `Flame` llegan en el formato esperado y si con `--pollinterval=3600` el bus queda limpio. Los códigos S.xx de «Qué hace la caldera» son orientativos.
- Contadores semanales (0.8.5): probados con respuestas simuladas. En la instalación real, el regulador ya lee él solo `HcStarts`, `HcHours`, `HwcStarts` y `HwcHours`; el resto, sin comprobar.
- Enchufe del receptor (0.8.4): probado con un enchufe simulado. Sin comprobar en casa: que el enchufe alimente solo al receptor; qué hace la caldera sin regulador en el eBUS (otras Vaillant vuelven a su mando a los 9-16 min; la parada repite `disablehc` cada 20 s); la comprobación por el quemador con la entidad real de «quemador de calefacción».
- Escritura de `-` para un campo `null` de `SetMode` (0.8.1): el formato real de lectura ya está visto (JSON plano con `value`), pero que ebusd acepte `-` al escribir `hwcflowtempdesired` no se ha comprobado; si no lo acepta, no se envía nada que cambie la caldera y la relectura lo dice.
- Esnifador (`sniffer.py`): probado con mensajes simulados, no con ebusd ni el Tado reales. Pendiente de ver: qué mensajes publica de verdad ebusd (su publicación está filtrada y `SetMode` es pasivo), si el add-on deja leer su registro (`/addons/<id>/logs` con el token de Supervisor) y si el ping está disponible en el contenedor de Home Assistant. Solo lee: no hay ninguna publicación MQTT en el módulo (lo comprueba una prueba).
- Comunicación (`comms.py`): probada con un gestor simulado, no en un Home Assistant 2026.11 ni con la caldera. Los tiempos (15 min de silencio, 5 °C durante 10 min) son una primera estimación: hay que mirar con qué frecuencia refresca ebusd la consigna del Tado antes de fiarse del aviso.
- Parada de seguridad (`safestop.py`): escribe `SetMode` con solo `disablehc` cambiado (definición en ebusd-configuration, `hcmode_inc.tsp`). Es la única excepción a la regla de confirmar de `CLAUDE.md`, autorizada por el propietario (11/12/2026); espera configurable (15 min por defecto). Primer uso real (11-12/12): no envió nada porque no pudo leer `SetMode`; la 0.7.1 acepta los dos formatos y dice qué ve. Sigue sin comprobar si ebusd publica `SetMode` (es pasivo), el formato exacto y si el receptor del Tado lo pisa. Orden seguro: «Probar sin enviar», «Parar ahora» un minuto mirando la caldera, y solo entonces activarla.
- Curva (`curve.py`) y aviso del Bridge (`bridge.py`): probadas con un gestor simulado, no cargadas en un Home Assistant 2026.11 ni con una caldera real. La curva solo propone; el cambio sigue el paso preparar + confirmar de `boiler.py`.
- Qué entidad del Bridge de Tado cambia de estado al caerse (hay que elegirla en las opciones).
- Reinicio de la caldera: no existe mensaje seguro en ebusd-configuration (solo d.96, valores de fábrica); no implementado.
- Ajuste del desfase con válvulas reales: respuesta de Tado y de las Zigbee, frecuencia con la que informan y si el desfase caliente supera ±5 °C.
- Que `current_temperature` de cada válvula Zigbee incluya su calibración.
- Zonas de Tado con varias válvulas.
- Escritura en una caldera real: ni que ebusd acepte `FlowsetHcMax` y `PumpPowerDesired` en el modelo concreto, ni que la caldera los aplique.
- Utilidad de los consejos y de la comparativa de ida con datos reales de varios días.
- La estimación de rendimiento (`calc.efficiency`) es teórica: no se ha contrastado con humos ni con gas medido.
- Aciertos de la detección automática en una instalación real.

## Pendiente
- En la instalación real: `--pollinterval=3600` (con 0 ebusd no arranca junto a `--scanconfig`), encender el sondeo a medida y comparar el registro de ebusd y los cortes del receptor con el diagnóstico del 16/12.
- Primera lectura real con «Leer de la caldera» (sin escritura activada).
- Valorar subir el mínimo de Home Assistant en `hacs.json`.
- Observar 2-3 días antes de pasar a Automático.
- Arreglo del estado «Sin datos» al arrancar el desfase (propuesto, sin hacer).
