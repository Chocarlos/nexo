# Skills declarativas

🌐 **Español** · [English](skills.en.md)

Nexo carga Skills como documentos (`SKILL.md`) y `manifest.json`. El descubrimiento
solo lee texto, valida el manifest y calcula un digest; no hace imports ni ejecuta
Python, shell ni scripts contenidos en una Skill.

Las Skills builtin cubren exploración, planificación, implementación, debugging,
testing, code review, seguridad, documentación y release readiness. Las Skills externas
se instalan de forma explícita y quedan deshabilitadas por defecto. Cada Skill declara
en su manifest las herramientas que necesita. Al crear una misión se conservan esas listas
declaradas; antes de ejecutar cada acción, el runtime compara la herramienta con las listas
activas y registra `skill_tool_violation` cuando no coincide. El valor por defecto de
`NEXO_SKILL_TOOL_ENFORCEMENT` es `audit`: registra sin bloquear. `off` desactiva el registro.
Una lista vacía no impone restricción. No hay modo `block`. La ejecución sigue pasando por
el registro normal de herramientas, que conserva scopes, política de riesgo, approvals,
redacción y evidencia.

## Superficies

```text
nexo skills list
nexo skills info <skill>
nexo skills verify <skill>
nexo skills enable <skill>
nexo skills disable <skill>
nexo skills install <zip-o-directorio> [--sha256 HEX]
nexo skills remove <skill>
```

También están disponibles `/skills ...`, `GET /skills` y el panel Skills de la Console.
En Desktop el mismo catálogo llega por `commands.list` al Command Palette; así la
superficie es consistente sin crear un segundo ejecutor ni un canal que evada el bridge.

La instalación valida instrucciones y recursos en un directorio temporal oculto antes
de publicar la Skill. Si falla el registro, retira únicamente la nueva instalación;
las Skills anteriores se conservan y se puede reintentar con el paquete corregido.

## Contrato de una Skill externa

```text
skill-id/
  SKILL.md
  manifest.json
  resources/       # opcional, solo archivos declarados
```

El manifest declara versión de API, compatibilidad, scopes (`workspace`, `conversation`
o `global`), herramientas, scopes de herramientas, modos permitidos, dependencias y
output contracts. `trust_level` solo admite `declarative` o `adapter`; un adapter sigue
sin poder importar código desde el cargador.

### Skills del mercado sin manifest.json

Una carpeta o un ZIP con solo `SKILL.md` en la raíz también se puede instalar. Nexo lee
el frontmatter YAML inicial (`name`, `description`, `version`, `tags` o `triggers`) y
construye el manifest declarativo: el `name` se convierte en el id y los archivos
declarativos seguros (`.md`, `.txt`, `.json`, `.yaml`, `.yml`) bajo `references/`,
`resources/` y `examples/` se declaran como recursos de la Skill. El resto de archivos
(scripts, binarios, imágenes) se descarta. La validación es la misma de siempre: sin
traversal de rutas, sin enlaces simbólicos y publicación transaccional con staging
oculto. Si el frontmatter no trae campos útiles, la Skill se adapta con el nombre del
paquete y la descripción genérica.

### Selección híbrida y lectura progresiva

Las Skills builtin se seleccionan por señales del objetivo del turno. Las Skills de
workspace que habilites (`nexo skills enable <id>`) también se auto-seleccionan: una
coincidencia de tokens del objetivo con el id o el nombre basta para activarlas, y las
coincidencias sueltas de la descripción no bastan, para que el ruido del prompt no
dispare Skills ajenas. Ambas comparten los mismos cupos, filtro de modo y fallback.

Cuando una Skill declara recursos, la guía del turno incluye un índice compacto
(`Referencias ... via read_file: skills/<id>/references/...`). El modelo abre con
`read_file` solo la referencia que necesita, en lugar de inflar el prompt con todos
los archivos de una Skill grande.
