# Seguridad de StreamGrab

## Principios aplicados

- No ejecutar código, instaladores ni comandos recibidos desde Internet.
- Aceptar como entrada únicamente URLs válidas de YouTube y volver a validar cada elemento de una lista.
- Descargar miniaturas y transmisiones solamente desde dominios oficiales permitidos.
- Mantener el acceso a la sesión de Edge desactivado hasta que el usuario lo solicite explícitamente.
- Limitar tamaños y tiempos de espera de las respuestas remotas.
- Restringir la papelera a archivos multimedia creados con el patrón de nombre de StreamGrab.
- Fijar las versiones de todas las dependencias utilizadas en una publicación.

## Actualizaciones seguras con GitHub

El cliente puede consultar una Release pública y avisar que existe una nueva versión, pero no debe descargar ni ejecutar silenciosamente un instalador. Antes de habilitar instalación automática se requiere:

1. Compilar en un entorno limpio y reproducible.
2. Firmar el ejecutable y el instalador con un certificado de firma de código.
3. Publicar el hash SHA-256 y una firma criptográfica separada de cada archivo.
4. Incluir la clave pública de verificación dentro de StreamGrab.
5. Verificar firma, hash, nombre esperado y versión antes de ofrecer la instalación.
6. Servir metadatos y archivos únicamente mediante HTTPS desde GitHub Releases.
7. Nunca incluir tokens de GitHub ni credenciales privadas dentro de la aplicación.

Hasta completar esos pasos, la actualización debe ser manual desde la página oficial de Releases.

## Publicidad

No se debe cargar código publicitario remoto dentro del proceso principal ni concederle acceso al sistema de archivos, historial o sesión del navegador. Un futuro panel de patrocinadores debe limitarse a contenido declarativo validado (texto, imagen HTTPS y enlace HTTPS), estar claramente rotulado como `Patrocinado` y abrir los enlaces únicamente por acción directa del usuario.

## Límites

Estas medidas reducen el riesgo, pero no garantizan invulnerabilidad. La protección final también depende de mantener Windows actualizado, distribuir el programa desde una fuente oficial y proteger la cuenta de GitHub con autenticación multifactor.
