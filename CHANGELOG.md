# Cambios

## [0.10.2] - 2027-01-01

- **«Caldera sin demanda» ya no decide con datos viejos.** Home Assistant puede tardar entre 5 y 30 minutos en preguntar a la nube de Tado: una estancia que acaba de pedir calor sigue saliendo «en reposo» y el receptor se podía reiniciar con demanda real. Ahora hace falta una lectura de las estancias posterior al inicio de la petición; mientras no llega, el estado dice que está esperando. Tampoco actúa si el bus lleva más de 5 minutos sin una orden del Tado.
- **Tope real de ida**: mientras la consigna sube, la caldera va siempre un mensaje por detrás y ese valor de paso (30-47 °C) se tomaba por un tope y se escribía en «Ida fijada en la caldera». Ahora el valor tiene que mantenerse 90 s, y no se compara nada si el bus está callado.
- **«La caldera no aplica lo que pide el Tado»** ya no salta en falso cuando d.71 no se ha leído desde el último reinicio: basta con el tope medido en el bus.

## [0.10.1] - 2026-12-22

- **Enchufe del receptor lento**: los enchufes Zigbee o Tuya cambian de estado en Home Assistant un momento después de la orden. Se comprobaba al instante, así que el reinicio se daba por fallido y **el receptor se quedaba sin corriente** (visto en una instalación real: 20 min apagado hasta el siguiente intento, y otro apagado de 7 min por la noche). Ahora se espera hasta 15 s a que el enchufe confirme.
- Un reinicio del receptor siempre termina dándole corriente, aunque el enchufe no confirme el apagado, y cuenta para el límite de uno por hora. Afecta al vigilante «Caldera sin demanda», al botón de reinicio y a la parada de seguridad.

## [0.10.0] - 2026-12-21

- **Caldera sin demanda** (`demand.py`, apagado por defecto): si el Tado sigue pidiendo calor a la caldera (≥ 30 °C en `SetMode`) y ninguna estancia de Tado pide calor durante los minutos elegidos (20 por defecto, 10-180), reinicia el receptor del Tado con el enchufe de las opciones (30 s sin corriente) para que mande una orden nueva. Solo cuenta los `climate` de la integración Tado (`tado`, `tado_ce`); una estancia sin datos (válvula sin conexión) no cuenta como «pide» y se nombra en el aviso. Como mucho un reinicio por hora (compartido con la parada de seguridad) y 6 al día; nunca mientras la parada tiene el receptor sin corriente. No escribe en la caldera. Interruptor, minutos, estado con registro y aviso en Home Assistant y por `notify`; sección nueva en «Ajustar caldera».
- Visto en una instalación real: con una válvula sin conexión, el receptor pidió 45-75 °C durante unas 14 h en un fin de semana con todas las demás estancias en reposo; reiniciarlo lo resolvía.

## [0.9.8] - 2026-12-21

- Comunicación Tado ↔ caldera, falsa alarma «El Tado no ha mandado ninguna orden»: el regulador repite la misma orden cada ~20 s, pero Home Assistant no registra un valor repetido. Ahora cuenta también cuándo se oyó `SetMode` en el bus (esnifador). En una instalación real la alarma saltaba durante horas con el Tado mandando su orden cada 22 s.
- Falsa alarma «La caldera no aplica lo que pide el Tado»: lo esperado ya no es solo d.71; también cuenta el tope medido o, si no lo hay, la anotación «Ida fijada en la caldera» cuando es menor que d.71. Con el ajuste de la caldera en 55 °C, pedir 68,5 y aplicar 55 es lo correcto.

## [0.9.7] - 2026-12-21

- Sondeo a medida: un mensaje solo se da por perdido si falla mientras los demás contestan (en los 3 minutos anteriores hubo alguna respuesta). Antes, una mala racha del enlace con el adaptador hacía abandonar mensajes que la caldera sí tiene (en una instalación real, `Flame` y `ModulationDesired` dejaron de pedirse hasta reiniciar).
- Un mensaje dado por perdido se vuelve a intentar cada 30 minutos; si contesta, vuelve a su ritmo.
- Pruebas: `habluetooth<10` en `requirements_test.txt` (la 10.0.1 rompe el entorno de pruebas de Home Assistant 2026.10).

## [0.9.6] - 2026-12-16

- Sondeo a medida: grupo nuevo «Bomba y potencia» (`WPPWMPower`, velocidad real de la bomba, d.15; `ModulationDesired`, modulación pedida al quemador), cada 30 s, saltando lo que ya refresca el regulador.
- Sensores «Velocidad de la bomba (d.15)» y «Potencia del quemador» (%; 0 con el quemador apagado), con marcadores en «Caldera y calle».

## [0.9.5] - 2026-12-16

- Bomba (d.14) con `PumpspeedDesired`: deja de ser solo lectura. El valor es el código del ajuste, comprobado en el manual de instalación de Vaillant ecoTEC plus VM/VMW ES (0020144295): 0 = automático, 1 = 53 %, 2 = 60 %, 3 = 70 %, 4 = 85 %, 5 = 100 %. Se muestra y se elige en porcentaje; se envía el código y se comprueba releyendo.
- `Param.read_only_names` pasa a `Param.aliases` (nombre y códigos). Un alias sin códigos sigue siendo de solo lectura.

## [0.9.4] - 2026-12-16

- Corrige 0.9.3: `FlowSetPotmeter` no siempre es el ajuste de la pantalla (en una caldera real daba 49,25 °C mientras la caldera aplicaba 55 °C). 0.9.3 copiaba ese valor a «Ida fijada en la caldera» y frenaba la curva por encima de él.
- «Tope real de ida» se **mide**: lo que aplica la caldera (`FlowTempDesired`) mientras el regulador pide al menos 1 °C más (`SetMode`). Si no se ha visto, es d.71. Si la caldera llega a aplicar más, se olvida.
- «Ida fijada en la caldera» se rellena con el tope medido; si no hay medida, no se toca la anotación.
- Aviso y curva usan el tope medido cuando está por debajo de d.71 (otro ajuste de la caldera limita).
- El potenciómetro se sigue leyendo y se muestra como «sin comprobar»; no decide nada.

## [0.9.3] - 2026-12-16

- Tope real de ida: se lee el ajuste de calefacción de la pantalla de la caldera (`FlowSetPotmeter`, solo lectura) con «Leer de la caldera» y con el sondeo a medida (grupo nuevo «Ajuste de la pantalla», cada 10 min). La caldera usa el menor entre d.71 (`FlowsetHcMax`, que es el tope del rango de la pantalla) y la pantalla.
- Sensores nuevos «Ajuste de la pantalla de la caldera» y «Tope real de ida» (con el aviso en el atributo `note`); se ven en «Ahora en la caldera».
- «Ida fijada en la caldera» se rellena sola con el tope real cuando la caldera lo da; si no lo da, sigue siendo una anotación a mano.
- Aviso si la pantalla limita por debajo de d.71: cambiar d.71 por encima no tendría efecto. La curva por temperatura exterior no propone subir por encima de la pantalla.
- `docs/tope-ida.md`: cómo dejar que mande d.71.

## [0.9.2] - 2026-12-16

- Bomba (d.14): en algunas calderas ebusd-configuration la llama `PumpspeedDesired` (mismo registro 0xa1, en `bai.0010011701`, HW 5502, y otros) en vez de `PumpPowerDesired`, y Smart Condens no la leía. Ahora prueba los dos nombres y recuerda el que contesta. Con `PumpspeedDesired` queda en **solo lectura** hasta comprobar su escala en una caldera real (`percent0` en vez de la lista auto/53/60/70/85/100).
- «Leer de la caldera» muestra el valor en bruto si la respuesta no se reconoce, para poder comprobar la escala.

## [0.9.1] - 2026-12-16

- Corrección de la guía: ebusd no arranca con `--scanconfig` y `--pollinterval=0` (`invalid arguments`, comprobado en ebusd 26.1). `docs/ebusd.md` y el texto de la sección «Sondeo a medida» indican ahora `--pollinterval=3600` (el máximo: como mucho un mensaje por hora, y ebusd se salta lo que ya se haya actualizado en ese intervalo). Si ya pusiste 0 y el add-on no arranca, cámbialo a 3600.
- `docs/ebusd.md`: nota sobre `--readonly` (solo con `--scanconfig=none`; sin envíos, el sondeo a medida no recibe respuesta).

## [0.9.0] - 2026-12-16

- Sondeo a medida (`poller.py`), apagado por defecto: con el sondeo propio de ebusd apagado (`--pollinterval=0`), pide a ebusd con un `get` (solo lectura) lo que el regulador no pide: llama y estado (`Flame`, `Statenumber`, cada 30 s), ida, retorno y caudal (`Status01`, `HwcWaterflow`, cada 30 s) y presión del agua (`WaterPressure`, cada 120 s). Ritmos ajustables. No pregunta lo que el regulador acaba de refrescar; una pregunta cada vez y al menos 5 s entre dos; tras 3 preguntas sin respuesta se frena 5 min (el doble cada vez, hasta 30 min); deja de pedir un mensaje que no contesta 5 veces seguidas; espera si se están leyendo los contadores. Interruptor, tres números y un sensor con su tabla en la pestaña «Esnifador», sección nueva «Sondeo a medida».
- Sensor «Qué hace la caldera» a partir de `Statenumber` (S.xx): calefacción, agua caliente, en espera o bloqueada por el regulador, con el código en el atributo `code`.
- Contadores semanales: `CounterStartattempts1` y `CounterStartattempts2` se pedían con otra mayúscula y nunca se recibían.
- `docs/ebusd.md` reescrito con lo medido en una instalación real: el sondeo de ebusd por Wi-Fi falla y ensucia el bus por la latencia, no por coincidir con el regulador; qué llega sin preguntar y cómo pasar a `--pollinterval=0` con el sondeo a medida.
- Compatible con 0.8.x: no cambia opciones ni entidades existentes; lo nuevo empieza apagado.

## [0.8.5] - 2026-12-14

- Contadores de la caldera una vez a la semana (`counters.py`): horas, arranques, tiempos de encendido, desactivaciones, horas hasta el mantenimiento y energía se piden a ebusd uno a uno (2 s entre cada uno), cada 7 días, con un `get`. Solo lee. Se ven en la pestaña «Esnifador» y hay un botón «Leer contadores ahora». Si un contador no contesta, se queda el valor de la semana anterior.
- `docs/ebusd.md`: cómo dejar en el filtro de ebusd solo los datos en vivo (ida, retorno, consignas, agua caliente, llama, presión, modulación y `SetMode`) para que deje de sondear los contadores a todas horas.

## [0.8.4] - 2026-12-14

- Parada de seguridad con enchufe del receptor (opción nueva, opcional): un enchufe que alimente SOLO al receptor del Tado en la caldera. Cuando la entidad de conexión elegida lleva desconectada el tiempo de espera: 1) reinicia el receptor (30 s sin corriente) y espera 10 minutos; 2) si no vuelve, lo deja sin corriente, para que no pise la orden, y para la calefacción con `disablehc`; 3) cada hora le devuelve la corriente 10 minutos para ver si conecta; 4) al volver la conexión, al soltar la parada o al apagarla, el receptor recupera la corriente. Como mucho un reinicio automático por hora. Si la parada no se puede enviar, se devuelve la corriente al receptor. El estado del corte se guarda y sobrevive a un reinicio de Home Assistant. Con enchufe no hay tope de 6 horas mientras el receptor está sin corriente (se reintenta cada hora).
- Comprobación real de la parada por el quemador: `SetMode` es un mensaje pasivo y ebusd, al pedírselo, devuelve lo último visto en el bus (puede ser nuestra propia escritura), así que no prueba que la caldera obedezca. Ahora, si a los 5 minutos de parar el quemador de calefacción (la entidad elegida en las opciones) sigue encendido sin estar calentando agua caliente, el estado dice «La caldera SIGUE CALENTANDO» y avisa una vez; si está apagado, «comprobado: quemador apagado». Atributo `burner` en el estado de la parada.
- Botón «Reiniciar receptor» (solo administradores) y atributo `receiver_cut` en el estado de la parada.

## [0.8.3] - 2026-12-13

- Parada de seguridad: el estado distingue una parada comprobada, pedida sin comprobar o pisada por el Tado. Antes decía «Calefacción parada» aunque el Tado hubiera pisado la orden. El atributo `result` del sensor lo da como `confirmada`, `sin comprobar` o `pisada`. Si al soltar la parada la caldera sigue parada, no la da por soltada.
- Parada de seguridad: al leer `SetMode` se ignoran los mensajes retenidos por el broker MQTT; solo cuenta la respuesta fresca de ebusd.
- Curva: la temperatura exterior solo se usa si el sensor ha informado en las últimas 2 horas, aunque su valor no cambie.

## [0.8.2] - 2026-12-13

- Botón «Ajustar ahora» en «Ajuste del desfase» (pestaña Desfase): con el modo en Automático, mira todas las estancias y escribe en el momento lo que haga falta, sin esperar los 10-20 minutos entre cambios. Mantiene el resto de las protecciones: tope de ±5 °C, 30 escrituras al día por válvula, y no juzga ni toca una válvula cuyo último cambio aún no se ha reflejado en la lectura (pasan unos 10 minutos). Fuera de Automático da un error en vez de escribir.

## [0.8.1] - 2026-12-12

- Parada de seguridad: acepta el `SetMode` que de verdad publica ebusd, con `hwcflowtempdesired` en `null` (sin valor). Antes lo daba por «mensaje que no se reconoce» y no podía parar. Los campos sin valor se escriben como `-` (el valor de reemplazo de ebusd), de modo que la caldera recibe el mismo byte que ya tenía; solo cambia `disablehc`. Si la caldera no acepta el `-`, la relectura lo detecta y no lo da por bueno.

## [0.8.0] - 2026-12-12

- Pestaña «Esnifador» (`sniffer.py`): solo escucha, no envía nada al bus, a ebusd ni al Bridge. Tabla en vivo, con filtro (todo / lo que manda el Tado / errores de ebusd / Bridge y red), de: los cambios que el Tado hace en `SetMode` (vía MQTT de ebusd), los avisos de ebusd (señal del bus perdida, reinicio, y líneas de su registro con arbitraje, tiempos agotados, errores o colisiones) y las caídas del Bridge. Debajo, un resumen de todos los mensajes que publica ebusd (veces, último valor, cuándo se vio y cuándo cambió).
- Cuando el Bridge pasa a «desconectado», anota cuántos avisos de ebusd hubo en los 5 minutos anteriores y comprueba la red a los 30 s y a los 5 min: ping al Bridge, internet y nube de Tado, con una lectura en palabras de dónde está el fallo.
- Dos opciones nuevas, ambas opcionales: IP o nombre del Bridge (para el ping) y identificador del add-on de ebusd (para leer sus avisos). Sin ellas el esnifador sigue con MQTT y sin ping.

## [0.7.1] - 2026-12-12

- Parada de seguridad: la lectura de `SetMode` acepta los dos estilos de ebusd (un JSON en el tema del mensaje, o un tema por campo) y usa el orden de campos de ebusd-configuration; antes solo entendía el JSON.
- Cuando no puede leer `SetMode`, el estado dice qué ha visto (nada, solo algunos campos, o un mensaje que no reconoce) y «Probar sin enviar» lo muestra.
- Tras un fallo reintenta cada 5 minutos como mucho y avisa una sola vez por episodio.

## [0.7.0] - 2026-12-11

- Apartado «Comunicación» en la pestaña «Ajustar caldera»: vigila la orden que el Tado manda por ebusd y la que la caldera aplica. Avisa si el Tado no manda nada en 15 minutos, si la caldera no aplica lo pedido (más de 5 °C de diferencia durante 10 minutos, contando el tope d.71) o si ebusd no da datos durante 5 minutos, y avisa cuando se restablece.
- Menú «Si falla la comunicación»: solo avisar, o preparar valores de seguridad (tope de ida y bomba que eliges). Nunca se envía solo: pasa por preparar, confirmar por un administrador y relectura de la caldera.
- Parada de seguridad (`safestop.py`, apagada por defecto): si la entidad del Bridge de Tado pasa a «desconectado» (`off`) durante el tiempo que elijas (15 minutos por defecto, de 1 a 120), pide a la caldera que pare la calefacción cambiando solo `disablehc` de `SetMode`, la repite cada 20 s mientras siga así, y la suelta tras 1 minuto conectado o a las 6 horas. «No disponible» o «desconocido» nunca la disparan. Si ebusd no da `SetMode` completo en JSON, no envía nada. Botones: «Probar sin enviar», «Parar ahora» y «Soltar». Es una escritura sin confirmar cada vez, así que choca con la regla de `CLAUDE.md` hasta que el propietario la cambie.
- No hay reinicio de la caldera.

## [0.6.0] - 2026-12-09

- Curva con la temperatura exterior (opcional): propone el tope de ida (d.71) a partir de la media de 6 horas de la calle (55 °C a 5 °C fuera, +1 °C por cada grado menos, entre 45 y 65). Solo propone: tú la preparas y confirmas, y la caldera se vuelve a leer; solo se da por buena si devuelve el valor pedido.
- Límites: cambio mínimo de 3 °C, 6 horas entre cambios y 3 al día. Sin dato de la calle de la última hora no propone nada.
- Aviso si el Bridge de Tado (o la entidad que elijas) deja de responder 10 minutos, y otro cuando vuelve. Se muestra en Home Assistant y, si lo indicas, por un servicio `notify`.
- La caldera no se reinicia: ebusd no ofrece un comando seguro para ello.

## [0.5.0] - 2026-12-01

- Vista «Desfase»: ajuste de las válvulas Tado y Zigbee con la sonda de cada estancia, con modos Observar (inicial), Automático y Apagado, e interruptor por estancia.
- Límites de cambio, valor seguro si falla la sonda y vuelta al valor original al salir de Automático.
- Desfase medio de cada válvula con el radiador frío y caliente.

## [0.4.1] - 2026-12-01

- Corregido: los marcadores sin dato (por ejemplo «Rendimiento ahora» sin calefacción) mostraban «La entidad no es numérica»; ahora dicen que no hay dato.
- Las versiones se publican en GitHub y HACS muestra su número.

## [0.4.0] - 2026-12-01

- Vista «Condensación»: marcador en directo, tiempo condensando, rendimiento estimado y gráficas.
- Comparativa por temperatura de ida anotada y «Mejor ida probada».
- Sensores opcionales: consigna que pide el termostato y la que aplica la caldera.
- El consejo propone bajar la ida desde un retorno medio de 45 °C (antes, por encima de 50).

## [0.3.0] - 2026-11-27

- Integración con Gas TUR: precios con impuestos e historial, término fijo en el coste diario, contador en m³ y costes en el panel.

## [0.2.0] - 2026-11-27

- El asistente de instalación detecta las entidades, propone las estancias y las crea.

## [0.1.0] - 2026-11-27

- Primera versión: análisis por estancia, consejo de temperatura de ida, gas antes y después, panel propio y ajuste de ida y bomba por ebusd con confirmación.
