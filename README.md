# Monitor casa — Nimbus + contador

Recoge datos de la bomba de calor **Ariston Nimbus** (Ariston NET) y del **contador**
(e-distribución) con GitHub Actions y los guarda en una **Google Sheet**.

| Flujo | Cada cuánto | Escribe en |
|---|---|---|
| `Nimbus (Ariston NET)` | cada 10 min | «Registro Nimbus» (ida, depósito, zonas), «Ajustes Nimbus» (cuando cambian, y una vez al día), «Nimbus» (kWh diarios de calefacción y ACS) |
| `Contador (e-distribución)` | 08:17 y 20:17 | «Lecturas» (lectura y potencia cada ~5 min) |

Todo es **solo lectura**: no cambia nada en la Nimbus ni programa o borra consultas en
e-distribución. Las consultas recurrentes semanales las sigue gestionando la tarea de
Claude; si la última termina en 3 días o menos, el log del flujo lo avisa.

## Puesta en marcha (una vez)

### 1. La Google Sheet
1. Crea una hoja nueva en Google Sheets (p. ej. «Monitor casa»).
2. Copia su id: es lo que va entre `/d/` y `/edit` en la URL.

Las pestañas se crean solas con su cabecera la primera vez que corre cada flujo.

### 2. Una cuenta de servicio de Google (para que el script escriba en la hoja)
1. Entra en <https://console.cloud.google.com/>, crea un proyecto (p. ej. «monitor-casa»).
2. *APIs y servicios → Biblioteca* → activa **Google Sheets API**.
3. *APIs y servicios → Credenciales → Crear credenciales → Cuenta de servicio*. Ponle un
   nombre; no hace falta darle roles.
4. Entra en la cuenta creada → pestaña *Claves* → *Agregar clave → Crear clave nueva → JSON*.
   Se descarga un fichero `.json`: guárdalo bien, es una contraseña.
5. Copia el email de la cuenta de servicio (acaba en `iam.gserviceaccount.com`) y
   **comparte la Google Sheet con ese email como Editor**.

### 3. El repositorio en GitHub
1. Crea un repositorio nuevo y sube estos ficheros (con la carpeta `.github`).
   - **Público** = minutos de Actions ilimitados y gratis. Las contraseñas van en
     *Secrets* (nunca se ven) y los datos van a la hoja, no al repositorio.
   - **Privado** = 2.000 min/mes gratis: no llegan para cada 10 min. En ese caso cambia
     el cron de `nimbus.yml` a `"*/30 * * * *"`.
2. *Settings → Secrets and variables → Actions → New repository secret*, y crea:

| Secret | Valor |
|---|---|
| `ARISTON_USER` | tu email de Ariston NET |
| `ARISTON_PASSWORD` | tu contraseña de Ariston NET |
| `EDIST_USER` | tu usuario de e-distribución |
| `EDIST_PASSWORD` | tu contraseña de e-distribución |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | el contenido entero del `.json` del paso 2 |
| `SHEET_ID` | el id de la hoja del paso 1 |
| `ARISTON_GATEWAY` | *(opcional)* id de la instalación; si no está, se usa la primera de la cuenta |
| `EDIST_CUPS` | *(opcional)* CUPS del suministro; si no está, se usa el primero de la cuenta |

### 4. Primera prueba
*Actions* → elige cada flujo → **Run workflow**. En un minuto o dos deberías ver filas en
la hoja. Si algo falla, el log dice en qué paso.

## Privacidad
- El código no contiene datos personales: usuario, contraseñas, id de la hoja, CUPS e id
  de la instalación se leen de *Secrets* o se detectan al vuelo.
- En un repositorio público los logs de Actions los puede ver cualquiera. Por eso los
  scripts no imprimen lecturas, temperaturas, CUPS ni direcciones; el CUPS y el id de la
  instalación detectados se ocultan en el log (`***`), igual que los *Secrets*, y los
  errores se muestran sin detalles que puedan llevar datos.
- Las capturas de pantalla para depurar e-distribución (muestran nombre, NIF y
  dirección) solo se guardan si el repositorio es **privado**.
- Los datos solo se guardan en tu Google Sheet: déjala compartida únicamente contigo,
  la cuenta de servicio y quien tú quieras.

## A tener en cuenta
- GitHub puede retrasar los flujos programados unos minutos; no son exactos.
- En repositorios públicos, GitHub desactiva los flujos programados tras 60 días sin
  actividad en el repo (te avisa por email). Basta con volver a activarlos o hacer un commit.
- La web de e-distribución no tiene API oficial; si cambian el diseño o el inicio de sesión
  (p. ej. un captcha), el flujo del contador puede dejar de funcionar.
- Los kWh diarios de Ariston no siempre coinciden día a día con el contador; las sumas
  semanales sí.
