# CazaOfertas

Revisa promos de viaje desde Córdoba y Buenos Aires y avisa solo lo irrechazable. Python 3.9+, sin dependencias.

## Probar sin configurar nada

```
python cazaofertas.py --dry-run
```

Muestra cada promo publicada ahora y por qué avisaría o no.

## Avisos por Telegram

1. En Telegram, hablale a **@BotFather**, mandá `/newbot` y elegí un nombre. Te da un token: no lo compartas.
2. Abrí tu bot nuevo y mandale "hola".
3. En el repo: Settings > Secrets and variables > Actions > New repository secret. Creá `TELEGRAM_BOT_TOKEN` con el token.
4. Actions > cazaofertas > Run workflow. El bot te manda tu número por Telegram.
5. Creá otro secret, `TELEGRAM_CHAT_ID`, con ese número.
6. Run workflow otra vez, con "Mandar solo un aviso de prueba" marcado. Te tiene que llegar el mensaje.

Las 🚨 irrechazables suenan. Las ⭐ imperdibles llegan en silencio; para no recibirlas, poné `"avisar_imperdibles": false` en `config.json`.

Sin Telegram, las irrechazables crean un issue en el repo y GitHub te avisa por mail y en su app.

## Dejarlo corriendo

**Opción A: GitHub Actions (no necesita tu PC prendida).** Subí la carpeta a un repo y listo. Si es público, el código, los registros y las ofertas encontradas se ven; los secrets no. Corre cada 30 minutos; para probarlo ya, Actions > cazaofertas > Run workflow. Son unos 1.440 minutos por mes: en un repo privado, fijate que entren en el cupo de tu plan junto con tus otros repos.

**Opción B: tu PC o un servidor.** `python cazaofertas.py --loop 30`

## Vuelos por ruta (opcional)

Creá una cuenta gratis en Travelpayouts, conectá el programa Aviasales y cargá `TRAVELPAYOUTS_TOKEN`. Son precios guardados de búsquedas recientes de otros usuarios: confirmalos antes de comprar. Sin token, esta fuente se saltea.

## Cuándo avisa

Con cualquiera de estas tres:

- El precio **por persona** es menor al 65% del tope de su zona (`factor_irrechazable` en `config.json`).
- Está 40% o más debajo de lo habitual para esa ruta, una vez que juntó 5 precios.
- El título menciona un error de tarifa.

Los alojamientos avisan si la noche para dos cuesta menos que tu tope (`alojamiento` en `config.json`) o si anuncian 40% o más de descuento.

No repite la misma ruta durante 5 días, salvo que baje de precio. Si una fuente falla 6 veces seguidas, también avisa.

## Precios vigilados desde Córdoba

La fuente `paginas` mira cada 2 horas el precio "desde" de páginas fijas de ATI Viajes. Turismocity y Despegar quedaron desactivadas porque rechazan al bot (403). El primer precio que ve es el punto de partida; después avisa cuando baja más de 5% y está dentro de tu tope. Los lunes a las 9 manda un resumen con lo más barato.

## Agregar un blog

Si tiene RSS, sumá un bloque en `fuentes`:

```json
{ "nombre": "Otro blog", "tipo": "rss", "url": "https://ejemplo.com/feed/" }
```
