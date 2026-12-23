# SYSAlmacen · Pimienta Kids

Almacén web en español para registrar productos con precio, stock local, SKU aleatorio único, talla, color, categorías, atributos, etiquetas y hasta ocho fotos. Guarda cada talla o color con stock propio como un producto simple. El panel incluye fotos recientes, estado de sincronización y acceso a los registros del catálogo.

**Enviar a WooCommerce** crea un borrador con precio regular, descripción, categorías, etiquetas, atributos, stock inicial, portada y galería. Reutiliza categorías y etiquetas con el mismo identificador y nombre en WooCommerce y las crea cuando faltan. Los atributos se envían como atributos visibles del producto simple. Los envíos posteriores actualizan la misma ficha y conservan su estado de publicación. Marca **Enviar también el stock** cuando quieras reemplazar la cantidad remota con el stock local.

Los pedidos, ajustes y devoluciones hechos en WooCommerce se gestionan allí. Concilia las unidades locales con las ventas de la tienda antes de marcarlas para envío.

## Catálogo, descripciones y packs

- Crea categorías, atributos y etiquetas desde el menú Catálogo. Al registrar el producto, marca las categorías y etiquetas y completa los atributos aplicables. Si creas una opción en otra pestaña, pulsa **Actualizar opciones** para cargarla sin perder el formulario.
- En **Plantillas**, puedes crear, editar, eliminar y elegir una predeterminada. Escribe un texto con variables como `{producto} de Pimienta Kids. Material: {material}.`. La ficha toma el nombre y solicita el material. Los botones insertan imágenes y enlaces HTTPS, y reproducen archivos de video directos como MP4 o WebM. Las URL de páginas de video se guardan como enlaces. El HTML se filtra al guardar, mostrar y enviar a WooCommerce. WordPress puede aplicar su propio filtro al publicar. Editar una plantilla aplica el texto nuevo al volver a guardar la ficha. Eliminarla conserva la descripción de los productos que la usaban.
- En **Promoción por cantidad**, marca **Registrar precios por pack** y usa **Agregar pack** para cargar hasta 20 tramos. Escribe el precio total, por ejemplo 3 por S/ 50 y 6 por S/ 90. Para cobrar esos precios en el carrito, configura la regla de cantidad en WooCommerce. [Dynamic Pricing para WooCommerce](https://woocommerce.com/document/woocommerce-dynamic-pricing/)

## Registro y control de inventario

- **Duplicar ficha** copia los datos del producto, sus fotos y sus packs con un SKU nuevo y stock inicial en cero. En un alta, **Tallas y colores por lote** registra hasta 20 combinaciones con precio y stock propios. Las fichas quedan agrupadas en SYSAlmacen y cada una se envía como producto simple a WooCommerce, igual que el resto de los SKU.
- Guarda la ubicación, el stock mínimo y el costo unitario por SKU. El filtro **Por reponer** muestra las fichas en el mínimo o por debajo. La ficha muestra el margen bruto por unidad y el panel suma el valor al costo de las unidades con costo registrado.
- **Movimientos** permite registrar entradas, ventas, devoluciones y conteos. El conteo compara la cantidad física contra el saldo que viste al abrir el formulario y registra el ajuste. Cada movimiento conserva el saldo anterior, el saldo final, la fecha, el usuario y su motivo. Los cambios manuales de stock en la ficha también quedan en el historial.
- En **Movimientos → Ventas de WooCommerce**, verifica primero el saldo base local y activa el descuento automático. El servicio consulta pedidos cada minuto con las credenciales REST de WooCommerce. Descuenta pedidos pagados desde la activación, en proceso o completados, para SKU vinculados a esa tienda. Cada línea se aplica una vez. Si faltan unidades, aparece en pendientes y se reintenta al recuperar stock. Las devoluciones se registran cuando las unidades regresan al almacén. [API de pedidos de WooCommerce](https://woocommerce.github.io/woocommerce-rest-api-docs/#orders)

## Base de datos

SYSAlmacen puede usar MySQL o SQLite. En producción puedes crear el esquema independiente `sysalmacen` en el mismo servidor que SYSCRM y SYSFOOD y usar una cuenta limitada a esa base. Los productos, fotos JPG, usuarios, atributos, plantillas, promociones y referencias de WooCommerce se guardan en el motor elegido. Las instalaciones existentes siguen usando SQLite hasta que configures `ALMACEN_DB_DRIVER=mysql`.

Si usas SQLite, la base está en `data/almacen.sqlite3` o en el directorio configurado mediante `ALMACEN_DATA_DIR`. El esquema inicial está en `schema.sql` y las actualizaciones están en `migrations/`. SYSAlmacen lo crea y actualiza al iniciar.

Para consultar la versión del esquema desde PowerShell:

```powershell
& .\.venv\Scripts\python.exe -m flask --app app actualizar-bd
```

### Usar MySQL en Windows

Ejecuta desde `C:\SYSAlmacen` en PowerShell. El ejemplo usa el nombre de servicio `MySQL97`. Para una base nueva, ejecuta primero `mysql/crear-base.sql` y luego `mysql/003_inventario.sql`. `mysql.exe` pide la contraseña del administrador de la base. Guarda la contraseña generada para `sysalmacen_app` que MySQL muestra al crear la cuenta. Si la cuenta ya existe, se conserva su contraseña. [Creación de cuentas MySQL](https://dev.mysql.com/doc/refman/9.7/en/create-user.html)

```powershell
Set-Location C:\SYSAlmacen
git pull --ff-only origin main
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Preparar.ps1
$servicioMySQL = (Get-CimInstance Win32_Service -Filter "Name='MySQL97'").PathName
if ($servicioMySQL -notmatch '^\s*"?(.+?\\mysqld\.exe)(?:"|\s|$)') {
    throw 'Localiza mysql.exe en la carpeta bin de MySQL.'
}
$clienteMySQL = Join-Path (Split-Path -Parent $Matches[1]) 'mysql.exe'
Get-Content -LiteralPath .\mysql\crear-base.sql |
    & $clienteMySQL --batch -u root -p
if ($LASTEXITCODE -ne 0) { throw 'Falló la creación de la base sysalmacen.' }
Get-Content -LiteralPath .\mysql\003_inventario.sql |
    & $clienteMySQL --batch -u root -p
if ($LASTEXITCODE -ne 0) { throw 'Falló la actualización del esquema.' }
```

Para trasladar una instalación existente, detén el almacén y haz una copia SQLite antes de cambiar el motor. Si usas el servicio de Windows, ejecuta los comandos como administrador:

```powershell
Stop-Service SYSAlmacen
$python = '.\.venv\Scripts\python.exe'
$fecha = Get-Date -Format 'yyyyMMdd-HHmmss'
$copia = "C:\SYSAlmacen-respaldos\antes-mysql-$fecha.sqlite3"
& $python -m flask --app app respaldo $copia
if ($LASTEXITCODE -ne 0) { throw 'No se pudo respaldar SQLite.' }
notepad.exe .env
```

Actualiza estas variables en `.env` y guarda. Conserva `ALMACEN_SECRET_KEY`, los ajustes HTTPS y las credenciales de WooCommerce.

```dotenv
ALMACEN_DB_DRIVER=mysql
ALMACEN_DB_HOST=127.0.0.1
ALMACEN_DB_PORT=3306
ALMACEN_DB_NAME=sysalmacen
ALMACEN_DB_USER=sysalmacen_app
ALMACEN_DB_PASSWORD='PEGA_LA_CONTRASEÑA_GENERADA'
```

Con la base de destino vacía, importa el respaldo y arranca:

```powershell
& $python -m flask --app app actualizar-bd
if ($LASTEXITCODE -ne 0) { throw 'MySQL de SYSAlmacen no está listo.' }
& $python -m flask --app app migrar-sqlite $copia
if ($LASTEXITCODE -ne 0) { throw 'Falló la importación.' }
Start-Service SYSAlmacen
Invoke-RestMethod 'http://127.0.0.1:8002/health'
```

La importación copia los registros en una sola transacción y conserva los IDs y los vínculos con WooCommerce. La base de origen y su respaldo quedan disponibles. Si el destino ya tiene registros, el comando se detiene. Para una instalación nueva sin datos previos, ejecuta `crear-admin` en lugar de `migrar-sqlite`. Si MySQL sigue iniciándose cuando arranca Windows, el almacén responde con HTTP 503 mientras espera la base y recupera el acceso cuando MySQL está disponible.

El comando `respaldo` en modo MySQL crea una copia consistente en formato SQLite. Puedes restaurarla con `migrar-sqlite` en un esquema MySQL vacío. Para volver al estado anterior al cambio, detén el servicio, configura `ALMACEN_DB_DRIVER=sqlite` y apunta a la ubicación SQLite original. Las operaciones posteriores al cambio quedan en MySQL.

## Primera instalación en Windows

Requiere Git y Python 3.10 a 3.14. `py -0p` muestra las instalaciones que conoce el lanzador. Para la tarea de inicio automático, usa una instalación de Python para todos los usuarios. Abre PowerShell en la carpeta donde guardas tus sistemas y clona el repositorio con la cuenta que tiene acceso. [Instaladores oficiales para Windows](https://www.python.org/downloads/windows/)

```powershell
git clone https://github.com/palejoc/SYSAlmacen.git
Set-Location SYSAlmacen
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Preparar.ps1
$almacenPython = '.\.venv\Scripts\python.exe'
& $almacenPython -m flask --app app crear-admin paul
& $almacenPython .\app.py
```

El comando pide la contraseña dos veces sin mostrarla. Abre [http://127.0.0.1:8002](http://127.0.0.1:8002) desde el servidor. Si el puerto 8002 está ocupado, configura `ALMACEN_PORT` en `.env` y usa ese valor en el proxy y en los chequeos. La instalación usa su propio entorno Python, configuración y base de datos.

Si el lanzador y el PATH no detectan el Python que ya usas en el servidor, pasa su ruta completa al instalador. Cambia la ruta del ejemplo por la de tu instalación.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Preparar.ps1 -PythonExe 'C:\Program Files\Python313\python.exe'
```

## Conectar la tienda

1. En **WooCommerce → Ajustes → Avanzado → REST API**, genera una clave con permiso **Lectura/Escritura** para una cuenta con permisos para administrar productos.
2. En el perfil de WordPress de una cuenta que pueda subir archivos, genera una **Contraseña de aplicación** llamada `SYSAlmacen`. Usa el nombre de inicio de sesión de esa cuenta. [Documentación de WordPress](https://developer.wordpress.org/advanced-administration/security/application-passwords/)
3. Abre `.env` con `notepad.exe .env` y completa los valores. Usa la URL HTTPS final de WordPress, con su subcarpeta de instalación si corresponde. Configura la moneda de la tienda y restringe el acceso de Windows al archivo `.env` y a la carpeta de datos a los administradores y a la cuenta de la app.

```dotenv
WOO_URL=https://tu-tienda.com
WOO_KEY=ck_...
WOO_SECRET=cs_...
WP_USER=usuario_wordpress
WP_APP_PASSWORD='xxxx xxxx xxxx xxxx xxxx xxxx'
WOO_NEW_STATUS=draft
ALMACEN_CURRENCY=PEN
```

```powershell
& $almacenPython -m flask --app app probar-woo
```

Reinicia el proceso después de guardar `.env`. Crea una ficha con dos fotos y pulsa **Enviar a WooCommerce**. Revisa el borrador, la moneda, el stock y el orden de la galería. Edita la ficha en SYSAlmacen y vuelve a enviarla para comprobar que mantiene el mismo ID. Después de revisar el borrador, publícalo en WordPress. Si deseas publicar los productos nuevos directamente, configura `WOO_NEW_STATUS=publish`.

SYSAlmacen envía los productos con la [API REST v3 de WooCommerce](https://woocommerce.github.io/woocommerce-rest-api-docs/#products) y sube las fotos con la [API de medios de WordPress](https://developer.wordpress.org/rest-api/reference/media/#create-a-media-item). Las conexiones salen desde el servidor del almacén por HTTPS.

## Producción junto a SYSFOOD y SYSCRM

Para entrar desde otras computadoras, agrega un subdominio al proxy HTTPS existente. El ejemplo usa `almacen.pimientakids.com`. Apunta el DNS al proxy, configura el certificado con tu método actual y dirige el tráfico a `127.0.0.1:8002`.

```dotenv
ALMACEN_TRUSTED_HOSTS=localhost,127.0.0.1,almacen.pimientakids.com
ALMACEN_HTTPS=1
ALMACEN_PORT=8002
```

Si usas Nginx, agrega este bloque dentro del virtual host **HTTPS** del almacén.

```nginx
client_max_body_size 65m;
location / {
    proxy_pass http://127.0.0.1:8002;
    proxy_set_header Host $host;
    proxy_read_timeout 360s;
}
```

Con `ALMACEN_HTTPS=1`, inicia sesión por el subdominio HTTPS. La consulta local de salud sigue disponible por HTTP. Cierra la ejecución manual con Ctrl+C y registra la tarea desde PowerShell como administrador.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Registrar-Tarea.ps1
Get-ScheduledTask -TaskName SYSAlmacen
Invoke-RestMethod http://127.0.0.1:8002/health
```

La tarea inicia la app al arrancar Windows con la cuenta `SYSTEM`. Si ya usas un gestor de servicios, registra el ejecutable `.venv\Scripts\python.exe` con la ruta absoluta a `app.py` y el directorio de trabajo del repositorio. Ejecuta una sola instancia de SYSAlmacen por base de datos.

## Actualizar desde GitHub

Si SYSAlmacen ya está en MySQL, actualiza al **esquema 3** antes de reiniciar con el código nuevo. Haz un respaldo con el comando `respaldo` indicado más abajo. Desde Workbench como administrador, abre y ejecuta solo `mysql/003_inventario.sql`. Puedes comprobar la actualización con `SELECT version FROM sysalmacen.almacen_schema;`. Ejecuta `Preparar.ps1` para instalar las dependencias y `actualizar-bd` para comprobar que la aplicación reconoce el esquema 3. Después reinicia el servicio.

Para instalaciones con la tarea `SYSAlmacen`, desde la carpeta del repositorio y PowerShell como administrador:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Actualizar.ps1
Invoke-RestMethod http://127.0.0.1:8002/health
```

El script hace un respaldo, detiene la tarea, aplica `git pull --ff-only`, instala dependencias e inicia SYSAlmacen. Los respaldos quedan en la carpeta hermana `SYSAlmacen-respaldos`. Si administras el servicio por otro medio, respalda la base, detén ese proceso, ejecuta `git pull --ff-only` y `scripts\Preparar.ps1` y vuelve a arrancar el proceso.

Para crear un respaldo manual mientras SYSAlmacen funciona:

```powershell
$almacenPython = '.\.venv\Scripts\python.exe'
$almacenFecha = Get-Date -Format 'yyyyMMdd-HHmmss'
& $almacenPython -m flask --app app respaldo "..\SYSAlmacen-respaldos\almacen-$almacenFecha.sqlite3"
```

El respaldo contiene usuario, inventario y fotos. Respalda también `.env` por separado en un lugar restringido. Para recuperar un respaldo, detén SYSAlmacen y resguarda la carpeta de datos actual, incluidos los archivos `-wal` y `-shm` si existen. Crea una carpeta vacía, copia el respaldo allí como `almacen.sqlite3` y arranca la app con `ALMACEN_DATA_DIR` apuntando a esa carpeta.

## Si falla un envío

- En caso de error `401` o `403`, revisa las credenciales, sus permisos y que el servidor WordPress reciba el encabezado `Authorization`.
- Si recibes una redirección, usa la URL HTTPS definitiva. Las fichas quedan vinculadas a la URL de la tienda a la que se enviaron.
- Si el envío se interrumpe después de subir fotos, vuelve a pulsar **Enviar a WooCommerce**. SYSAlmacen recupera fotos ya subidas y busca el producto remoto por ID o por su SKU y referencia.
- Las fotos quitadas de una ficha salen de su galería en el siguiente envío. La biblioteca de WordPress conserva los archivos que ya existían.
