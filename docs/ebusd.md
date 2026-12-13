# ebusd: dejar en el bus solo los datos en vivo

## Por qué
La integración de Home Assistant de ebusd (`mqtt-hassio.cfg`) trae `filter-seen = 5`: todo mensaje que pase su filtro de nombres se lee del bus de forma periódica, uno cada `--pollinterval` segundos (5 por defecto). Su filtro por defecto incluye `count`, `energy`, `hours`, `starts`, `runtime`…, así que el bus se pasa el día releyendo contadores que casi no cambian, a la vez que el regulador (el Tado) manda sus órdenes.

## Qué hacer
1. Dejar en el filtro de ebusd solo los datos en vivo. En las opciones del add-on de ebusd, en el campo de opciones extra de la línea de comandos, añadir (una sola línea):

   ```
   --mqttvar=filter-name=^FlowTemp$|^ReturnTemp$|^FlowTempDesired$|^HwcTemp$|^HwcTempDesired$|^Flame$|^WaterPressure$|^ModulationDesired$|^SetMode$
   ```

   `^` y `$` hacen que el nombre tenga que coincidir entero. Si ya tienes un `filter-name` propio, sustitúyelo por este.

2. Comprobar que siguen existiendo las entidades que Smart Condens usa (ida, retorno, consigna pedida y aplicada, quemador de calefacción y de agua caliente, exterior). Si alguna sale de otro mensaje, añade su nombre exacto a la lista.

3. Los contadores (horas, arranques, energía, encendidos…) los pide Smart Condens una vez a la semana, uno a uno, con un `get` a ebusd (ebusd contesta aunque el mensaje no esté en su filtro). Se ven en la pestaña «Esnifador», sección «Contadores de la caldera (semanal)», y se pueden pedir a mano con «Leer contadores ahora».

Al quitar los contadores del filtro desaparecen sus entidades de ebusd en Home Assistant (y su historial deja de crecer).

## Sin comprobar
- Los nombres de mensajes vienen de ebusd-configuration (Vaillant, `bai`). Un modelo concreto puede no tener alguno; ese simplemente no aparece.
- El nombre exacto del campo de opciones extra depende de la versión del add-on.
