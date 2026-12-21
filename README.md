# Smart Condens

Integración de Home Assistant para ver si la temperatura de ida de una caldera de condensación es la adecuada, estancia por estancia, y cuánto cambia el gasto de gas.

## Qué muestra

- **Hoy:** consejo (subir, mantener o bajar), ida y retorno, temperatura exterior y estado de cada estancia: temperatura, válvula, desfase entre válvula y sonda, calor estimado del radiador.
- **Condensación:** si condensa ahora, cuánto tiempo en 24 h, rendimiento estimado, gráficas y comparativa por temperatura de ida.
- **Ondas:** gráficas de ida, retorno, calle y de cada estancia.
- **Desfase:** corrige solo (si lo activas) lo que marca cada válvula para que coincida con la sonda de la estancia.
- **Gas:** kWh por grado-día antes y después de un cambio, coste diario y cuánto sube o baja. Con [Gas TUR](https://github.com/manu8613/gas-tur), sus precios y costes.
- **Ajustar caldera** (opcional): tope de ida (d.71) y potencia de la bomba (d.14) por ebusd, siempre con confirmación.
- **Esnifador y sondeo a medida** (opcional): lo que pasa en el eBUS y, con el sondeo propio de ebusd apagado, lectura solo de lo que el regulador no pide (llama, estado, ida, retorno, caudal y presión), sin cargar el bus. Ver [docs/ebusd.md](docs/ebusd.md).
- **Caldera sin demanda** (opcional): si el Tado pide calor a la caldera y ninguna estancia lo pide, reinicia el receptor con su enchufe.
- **Tope real de ida**: lo mide con lo que aplica la caldera cuando el regulador pide más, y avisa si hay un límite por debajo de d.71. Ver [docs/tope-ida.md](docs/tope-ida.md).

Solo usa tarjetas propias de Home Assistant. Los textos de los indicadores están en español.

## Instalación

Requiere Home Assistant 2026.10 o posterior, con el registro histórico activo.

1. **Ajustes → Marketplace → Añadir desde enlace**, pega `https://github.com/manu8613/smart-condens` y descarga.
2. Reinicia Home Assistant.
3. **Ajustes → Dispositivos y servicios → Añadir integración → Smart Condens**. El asistente hace el resto; no hace falta ningún script ni token:
   - **Casa:** rellena lo que reconoce (ida y retorno de ebusd, quemador, arranques, contador de gas y exterior) y deja en blanco lo dudoso. Completa lo que falte y el precio del gas.
   - **Estancias:** marca las válvulas o termostatos. Los que solo calientan salen ya marcados.
   - **Una pantalla por estancia:** propone nombre, sonda (por zona o por nombre) y demanda. Corrige lo que quieras y añade los elementos del radiador y su posición en el anillo monotubo.
4. Abre **Smart Condens** en la barra lateral.

La detección se basa en nombres, zonas y tipos de sensor, así que **revisa cada propuesta**. Después puedes cambiar los datos de la casa en **Configurar**, y añadir o editar estancias desde la pantalla de la integración.

Haz una copia de seguridad antes de instalar.

## Con Gas TUR

Si [Gas TUR](https://github.com/manu8613/gas-tur) está instalado, no hace falta configurar nada más:

- **Precios:** término variable, impuesto de hidrocarburos e IVA; cada día con el precio de su historial. Los días anteriores al primer precio conocido usan ese primero. Los impuestos y el alquiler son los actuales.
- **Coste diario:** consumo más término fijo y alquiler del contador. El ahorro solo cuenta energía.
- **Contador:** el asistente propone su lectura en m³, que se pasa a kWh con su factor de conversión actual. También vale otro contador en kWh.
- **Panel:** coste de hoy y del mes, factura hasta hoy y previsión.

Si Gas TUR no da precios, no se calculan euros: no se cambia en silencio por el precio manual. Para usar el manual, desactiva «Usar los precios de Gas TUR» en **Configurar**. Si instalas Gas TUR después, recarga Smart Condens.

## Condensación y temperatura de ida

La caldera condensa cuando el retorno está lo bastante frío. Smart Condens lo toma cada 5 minutos, solo con el quemador en calefacción:

| Retorno | Marcador | Rendimiento estimado |
|---|---|---|
| 30 °C | Condensa bien | 94,9 % |
| 40 °C | Condensa bien | 91,9 % |
| 45 °C | Condensa poco | 89,8 % |
| 50 °C o más | No condensa | 87,1 % o menos |

El rendimiento es **teórico**, sobre poder calorífico superior: gas natural con un 25 % de exceso de aire, humos 5 °C por encima del retorno y 1 % de pérdidas por la carcasa. Sirve para comparar ajustes; no sustituye a un análisis de humos.

Para afinar la ida: cámbiala en la caldera, anótala en «Ida fijada», espera 3 días y, si todas las estancias llegan, baja 3 °C. La comparativa agrupa por esa anotación los últimos 60 días. «Mejor ida probada» es la de mayor rendimiento con al menos 6 horas de quemador y no más de un 10 % de muestras horarias de estancias pidiendo calor y quedándose 0,5 °C cortas. Con menos ida el quemador necesita más horas, y la calle cambia el resultado: compara días parecidos.

Opcional: en **Configurar** se pueden añadir la consigna de ida que pide el termostato (en ebusd, `SetMode flowtempdesired`) y la que aplica la caldera (`FlowTempDesired`) para verlas en la misma gráfica.

## Desfase de las válvulas

Una válvula mide pegada al radiador y marca más que la estancia, sobre todo con el radiador caliente: puede cerrar antes de tiempo. En la vista **Desfase** se elige el modo:

| Modo | Qué hace |
|---|---|
| Observar (inicial) | Muestra lo que cambiaría. No escribe nada |
| Automático | Ajusta cada válvula para que marque lo mismo que su sonda |
| Apagado | No escribe nada |

**Válvulas admitidas**

- **Tado** (integración oficial): se ajusta su offset con `tado.set_climate_temperature_offset`.
- **Zigbee** u otras con una entidad `number` de calibración (`local_temperature_calibration`) en el mismo dispositivo. Si sale «Válvula sin ajuste» y la entidad está en «desconocido», escribe un 0 una vez.
- La estancia necesita una **sonda propia**: la temperatura de la misma válvula no sirve.

**Cómo ajusta**

- Cada 5 minutos mira; cambia como mucho cada 20 (10 si la válvula está decidiendo al revés o la diferencia es de 2,5 °C o más).
- Pasos de 1 °C como máximo (2 si es urgente), nunca más allá de ±5 °C, y no toca diferencias de 0,4 °C o menos (o menores que el paso de la válvula).
- Como mucho 30 cambios por válvula y día. Con Tado, cada cambio gasta peticiones de su API: hace falta Auto-Assist o AI Assist; con el límite sin suscripción no es viable.
- Sin dato de la sonda no corrige. Si lleva media hora perdida, pone un valor seguro: el desfase medio en frío o, si aún no lo conoce, el original. Se da por perdida cuando su dispositivo no informa de nada en 3 horas o aparece no disponible.
- Si una válvula no reacciona a los cambios, la deja ese día y recupera su valor. «En el tope» continuo también indica que conviene revisarla.
- En Tado, el ajuste va a la **primera válvula** de la zona. Si la zona mide con otra, no tendrá efecto.

**Volver atrás:** al salir de Automático, excluir una estancia, borrarla, desactivar o eliminar la integración, cada válvula recupera el valor que tenía. Al **apagar o reiniciar** Home Assistant se queda el último ajuste; si va a estar parado mucho tiempo, pasa antes a «Observar». En verano, usa «Apagado».

El «Desfase medio» frío y caliente se aprende solo y sirve de referencia. La lógica se ha probado con simulaciones y válvulas simuladas; empieza observando.

## Qué esperar

| Dato | Cuándo aparece |
|---|---|
| Estado de las válvulas | Al momento («Abierta, esperando» la primera hora) |
| Subida y bajada en °C/h | Tras dos muestras horarias |
| Consejo de ida | Tras 12 horas, y 3 días después de un cambio |
| Condensación ahora | Al momento |
| Comparativa de temperaturas de ida | Con la primera hora de quemador; ganadora a partir de 6 |
| Inercia térmica | Tras 6 horas de enfriamiento |
| Gas antes y después | Con 3 días fríos en cada periodo; fiable a partir de 14 |

Son **estimaciones**. Los vatios del radiador suponen un reparto lineal de temperatura a lo largo del anillo y necesitan los elementos de cada radiador. Una estancia con sonda configurada que deje de responder aparece «Sin datos»: no se sustituye en silencio por la de la válvula.

## Cambiar ajustes de la caldera

Desactivado por defecto. **Escribe en ajustes de instalador de la caldera**: hazlo bajo tu responsabilidad y, si dudas, que lo haga un técnico.

Cómo se protege:

1. Se elige el valor nuevo (no envía nada).
2. **Preparar** lee el valor actual y muestra qué se va a cambiar y a qué afecta. Caduca a los 2 minutos.
3. **Confirmar** pide una segunda confirmación, vuelve a leer, escribe una sola vez y relee para comprobar.

Preparar y confirmar solo funcionan pulsados por un administrador (no desde automatizaciones), hay 60 segundos entre cambios y los rangos están limitados (ida 45–70 °C).

### Qué hace falta

- ebusd con MQTT y la caldera en el circuito `bai`.
- Que ebusd permita escribir: añadir `--accesslevel=install` a sus opciones.

Con esa opción, **cualquier cliente de tu MQTT** (o del puerto TCP de ebusd) puede escribir ajustes de instalador. Mitigación: usuario y contraseña en el broker, sin exponer los puertos de ebusd, y quitar la opción cuando termines.

Límites conocidos:

- d.71 es un **tope**: bajarlo limita la ida; subirlo puede no subirla si el mando de la caldera está más bajo.
- No todas las calderas lo admiten. En algunos perfiles de ebusd la escritura está marcada como no confirmada y se rechaza, y hay calderas que la ignoran. En ambos casos se avisa «NO aplicado».
- No es un control automático: nunca cambia nada por sí sola.

## Licencia

MIT. Creado por [manu8613](https://github.com/manu8613).
