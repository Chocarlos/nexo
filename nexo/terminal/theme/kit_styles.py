"""CSS del kit de widgets F2/F3 (compositor, markdown, pasos, diff).

Solo tokens del tema ($main, $accw, $add, $del...): las variables se
declaran en la generacion de ``styles.py`` y este bloque se concatena al
final de ``APP_CSS`` para que los widgets hereden la misma paleta. Las
piezas son autocontenidas: el lider las cablea en ``TerminalFaceApp``.
"""

KIT_CSS = """
    /* --- Kit de widgets F2/F3 (tui-preview-spec) -------------------------- */

    /* Compositor multinea: altura 1..6 filas la gestiona el propio widget
       (+2 del borde tall); el placeholder se pinta sin foco y sin texto. */
    Composer {
        background: $panel2;
        border: tall $line;
        padding: 0 1;
        height: 3;
    }
    Composer:focus {
        background-tint: transparent;
        border: tall $accent;
    }

    /* Mensaje del asistente: el Markdown pinta sus bloques con tokens Rich
       (codigo en linea sobre s2, bloques con borde line2 y fondo s1). */
    MarkdownMessage {
        background: $main;
        color: $text;
        padding: 0 1;
        height: auto;
    }

    /* Pasos del turno y diff: foco con superficie de acento suave ($accw),
       sin desplazar el contenido (sin borde de foco). */
    TurnSteps {
        background: $main;
        color: $text;
        padding: 0 1;
        height: auto;
    }
    TurnSteps:focus { background: $accw; }

    DiffView {
        background: $main;
        color: $text;
        padding: 0 1;
        height: auto;
    }
    DiffView:focus { background: $accw; }

    /* --- Kit S5: widgets restantes (tui-preview-spec secciones 3-4) ------- */

    /* Chips del compositor: fila unica; sin padding CSS para que el
       hit-testing de clic use coordenadas de strip directas. */
    ChipBar {
        background: $panel;
        color: $muted;
        height: 1;
        width: 100%;
    }

    /* Popup de autocompletado: flotante que la pantalla ancla junto al
       compositor; alto acotado y foco con borde de acento. */
    CompletionPopup {
        background: $panel2;
        color: $text;
        border: tall $line2;
        height: auto;
        max-height: 10;
        min-width: 20;
    }
    CompletionPopup:focus { border: tall $accent; }

    /* Fila de herramienta del turno: misma base que TurnSteps. */
    ToolRow {
        background: $main;
        color: $text;
        padding: 0 1;
        height: auto;
    }
    ToolRow:focus { background: $accw; }

    /* Banner fijo (aprobacion estrecha, errores, avisos): nunca crece mas
       de tres filas y el color de nivel lo pone la clase level-*. */
    Banner {
        height: auto;
        padding: 0 1;
        color: $text;
    }
    Banner.level-info { background: $panel2; border-top: $line2; }
    Banner.level-warn { background: $warnw; border-top: $orange; }
    Banner.level-error { background: $badw; border-top: $red; }

    /* Pie de atajos contextuales: fila unica al pie de la pantalla. */
    KeyHints {
        background: $panel;
        color: $muted;
        height: 1;
        width: 100%;
    }

    /* --- Controles nativos con el tema (F2): Switch y Checkbox ------------ */

    Switch {
        background: $panel2;
        border: tall $dim;
        background-tint: transparent;
    }
    Switch:focus { border: tall $accent; }
    Switch > .switch--slider { color: $accent; background: $panel; }
    Switch.-on > .switch--slider { color: $green; background: $panel; }
    Switch:hover > .switch--slider { color: $accent; background: $panel3; }
    Switch.-on:hover > .switch--slider { color: $green; background: $panel3; }

    Checkbox {
        color: $text;
        background: $panel2;
        background-tint: transparent;
    }
    Checkbox > .toggle--button { color: $dim; background: $panel2; }
    Checkbox.-on > .toggle--button { color: $green; background: $panel2; }
    Checkbox > .toggle--label { color: $text; background: $panel2; }
    Checkbox:focus > .toggle--label { color: $text; background: $accw; }
"""
