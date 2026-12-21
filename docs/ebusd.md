# ebusd junto a un regulador (Tado u otro) en el mismo eBUS

## El problema
ebusd con el adaptador por Wi-Fi (`ens:IP`) y su sondeo propio activo (`--pollinterval`) puede ensuciar el bus que comparte con el regulador. En una instalación real, con el sondeo cada 30 s, durante 70 minutos:

- 10 lecturas correctas de ebusd y 117 fallidas (arbitraje perdido, sin señal, sin respuesta).
- 122 «arbitration won in invalid state»: el adaptador gana el bus para ebusd cuando ebusd ya ha desistido por la latencia de la Wi-Fi, y el mensaje queda a medias en el bus.
- 323 «signal lost» y 6 cortes de la conexión TCP con el adaptador.

Los fallos no estaban pegados a los mensajes del regulador (mediana de 15 a 40 s después del último): no es que se pisen al hablar a la vez, es la latencia del enlace con el adaptador. Por eso **no sirve** preguntar «justo después» del regulador.

## Lo que ya llega sin preguntar
El propio regulador lee la caldera, y ebusd publica esas respuestas solo con escuchar. En esa instalación (Vaillant `bai`, regulador en QQ=10) llegaban así cada 2-4 minutos: `Status01` (ida, retorno, ACS, bomba), `Status02`, `FlowTempDesired`, `Gasvalve`, `CirPump`, `HwcWaterflow`, `HcStarts`, `HcHours`, `HwcStarts`, `HwcHours`, `Currenterror`, `IonisationVoltageLevel` y `WPPWMPower`; y escribía `SetMode` (modo, consigna de ida y de ACS) y `StatusCirPump`.

Solo con sondeo: `WaterPressure`, `Flame`, `Statenumber` (el S.xx de la pantalla), modulación, ventilador, horas de bomba y contadores de energía.

## Qué hacer
1. **Dejar el sondeo propio de ebusd al mínimo.** En las opciones del add-on, en las opciones de línea de comandos, cambiar `--pollinterval=N` por:

   ```
   --pollinterval=3600
   ```

   Para que Smart Condens pueda **escribir** d.71 o d.14 (registros de instalador), añadir también `--accesslevel=install`. Sin esa opción ebusd lee, pero no escribe, y Smart Condens responde «NO aplicado». Con ella, cualquier cliente MQTT que pueda publicar en los temas de ebusd puede cambiar ajustes de instalador: el broker debe pedir usuario y contraseña.

   Dejar `--scanconfig` (ebusd identifica la caldera al arrancar). **No usar `--pollinterval=0`:** ebusd (comprobado en 26.1) no arranca con `--scanconfig` y `--pollinterval=0` («scanconfig without polling may lead to invalid files included for certain products!», `invalid arguments`). El máximo que admite es 3600: como mucho un mensaje por hora, y ebusd se salta un mensaje que ya se haya actualizado por otra vía dentro de ese intervalo (el regulador o el sondeo a medida). Las entidades de ebusd siguen existiendo; se actualizan cuando el regulador las lee o cuando Smart Condens las pide.

2. **Encender «Sondeo a medida»** en la pestaña «Esnifador» de Smart Condens. Pide a ebusd, con un `get` (solo lectura), lo que el regulador no pide:

   | Grupo | Mensajes | Cada (por defecto) |
   |---|---|---|
   | Llama y estado | `Flame`, `Statenumber` | 30 s |
   | Ida, retorno y caudal | `Status01`, `HwcWaterflow` | 30 s |
   | Presión del agua | `WaterPressure` | 120 s |
   | Bomba y potencia | `WPPWMPower`, `ModulationDesired` | 30 s |
   | Potenciómetro (sin comprobar) | `FlowSetPotmeter` | 600 s |

   - Si el regulador acaba de refrescar un mensaje, no se pregunta.
   - Una pregunta cada vez, al menos 5 s entre dos.
   - Freno: tras 3 preguntas seguidas sin respuesta se para 5 minutos, y el doble cada vez (hasta 30 min). Una respuesta lo suelta.
   - Un mensaje que no contesta 5 veces seguidas mientras los demás sí contestan se deja de pedir y se reintenta cada 30 minutos.
   - No pregunta mientras se leen los contadores semanales.
   - El sensor «Qué hace la caldera» traduce `Statenumber`: calefacción (S.1-S.8), agua caliente (S.10-S.17, S.20-S.24), bloqueada por el regulador (S.30, S.31, S.36, S.39-S.42) o en espera. Orientativo: los códigos cambian algo según el modelo.

3. **Los contadores** (horas, arranques, energía…) se siguen pidiendo una vez a la semana (sección «Contadores de la caldera»).

4. **Mejorar el enlace con el adaptador.** Cada pregunta que se pierde por la Wi-Fi puede dejar basura en el bus. Si no hay cable (el adaptador C6 admite un módulo Ethernet USR-ES1), mejorar la cobertura donde está la caldera y vigilar en la tabla del sondeo cuántas preguntas se contestan.

## Volver atrás
Apagar «Sondeo a medida» y volver a poner `--pollinterval` como estaba.

## Solo escuchar (sin ningún envío de ebusd)
`--readonly` no se puede combinar con `--scanconfig` salvo con `--scanconfig=none` (sin mensaje de identificación al arrancar). En ese modo ebusd no envía nada, así que el sondeo a medida y los contadores no reciben respuesta. Sin probar.

## Sin comprobar
- Que ebusd conteste un `get` de un mensaje que no está en el filtro de su integración de Home Assistant. Si se usa `filter-name`, incluir los mensajes de la tabla.
- Los nombres vienen de ebusd-configuration (Vaillant, `bai`). Otro modelo puede no tener alguno; simplemente no contesta.
