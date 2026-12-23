# Extras opcionales

🌐 **Español** · [English](extras.en.md)

Nexo mantiene las capacidades pesadas fuera de las importaciones normales del
runtime. Consulta `nexo extras list` para ver los extras conocidos, su tamano
aproximado, plataformas y estado de instalacion.

| ID | Capacidad | Tamano aprox. | Plataformas |
| --- | --- | ---: | --- |
| `document-conversion` | Conversion local de documentos Office heredados con LibreOffice | ~365 MB | Windows, macOS, Linux |
| `universal-extraction` | OCR, audio, formatos cientificos y multimedia | ~484 MB | Windows, macOS, Linux |

La instalacion valida SHA-256 del ZIP (si se proporciona al instalador) y
calcula SHA-256 del arbol instalado. Los bundles deben ser obtenidos de una
fuente de release confiable e instalarse con `nexo extras install <ruta.zip>`.
Los bundles de estos dos IDs aun no se publican en el catalogo integrado; el
comando por ID lo indica en vez de descargar un archivo no fijado.

Los modulos Python se importan desde `nexo.extras` solo cuando una integracion
los solicita. Instalar el bundle no concede acceso adicional al workspace ni
omite los limites, timeouts o politicas de Nexo. No se descargan binarios
pesados durante la extraccion de archivos.

Para comprobar o retirar un bundle instalado:

```text
nexo extras verify <id>
nexo extras remove <id>
```
