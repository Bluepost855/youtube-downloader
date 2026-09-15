# Descargador de YouTube

Aplicación gráfica moderna para guardar videos públicos de YouTube como MP4 o extraer el audio como MP3.

Los videos MP4 usan H.264 con audio AAC para ofrecer compatibilidad directa con el Reproductor multimedia de Windows.

## Funciones

- Análisis automático al pegar, con miniatura, título, canal y duración.
- Selector de calidad desde 360p hasta la mejor disponible.
- Descarga de videos individuales, Shorts o listas completas.
- Las listas se detectan por su identificador y cada elemento se descarga individualmente.
- Las listas completas se guardan en una carpeta propia, numeradas en su orden original.
- Si un elemento de una lista no está disponible, la aplicación continúa con los demás.
- Conversión a MP3, cancelación y progreso en tiempo real.
- Historial persistente y acceso rápido a la carpeta de destino.
- Selección múltiple, selección total y papelera individual para eliminar archivos descargados.
- Reproductor integrado, volumen y controles de reproducción.
- Inicio anticipado del motor multimedia para una reproducción más rápida.
- Modos claro y oscuro.

## Requisitos

- Python 3.10 o superior.
- `yt-dlp` y su solucionador de JavaScript, incluidos en `requirements.txt`.
- FFmpeg, instalado automáticamente mediante `imageio-ffmpeg`.
- El reproductor usa los módulos portátiles de VLC incluidos en `vendor/`.

## Instalación

```powershell
py -3 -m pip install -r requirements.txt
```

## Ejecución

Haz doble clic en `iniciar.bat`.

También puedes iniciarla manualmente:

```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python314\python.exe" streamgrab.py
```

Pega un enlace público de YouTube, elige el formato y la carpeta y pulsa **Descargar**.

Las descargas públicas no necesitan iniciar sesión. Para una lista privada propia, activa **Descargar lista completa** y **Acceso privado (Edge)**; StreamGrab consultará localmente la sesión activa de Edge sin exportar ni guardar cookies. El contenido con DRM u otros controles de acceso no es compatible.

## Seguridad

- Solo se aceptan enlaces HTTPS de YouTube y recursos multimedia servidos por dominios oficiales.
- Las miniaturas tienen dominio, tipo y tamaño limitados.
- La papelera solo puede eliminar archivos MP3/MP4 con el patrón generado por StreamGrab; no sigue enlaces simbólicos.
- El historial se valida, tiene límite de tamaño y se guarda de forma atómica.
- Las dependencias están fijadas a versiones verificadas para que cada compilación sea reproducible.
- Las futuras actualizaciones desde GitHub serán solo avisos hasta que exista un instalador firmado y verificable.

Consulta [SECURITY.md](SECURITY.md) para el modelo de seguridad y el proceso de publicación recomendado.
