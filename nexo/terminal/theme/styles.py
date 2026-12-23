"""Tema de la cara Textual: variables CSS desde nexo/terminal_theme.py y hoja de estilos de la app."""

# pyright: reportMissingImports=false

from __future__ import annotations

from nexo.terminal.theme.kit_styles import KIT_CSS
from nexo.terminal.theme.shell_styles import SHELL_CSS
from nexo.terminal_theme import TerminalTheme, current_theme

_FACE_THEME: TerminalTheme = current_theme()


def _css_vars(theme: TerminalTheme) -> str:
    """Bloque de variables del CSS de Textual, generado desde los tokens Nexo.

    Fuente unica: nexo/terminal_theme.py replica los tokens de la direccion
    visual v1 del Desktop (desktop/src/renderer/design/theme.css). Los nombres
    $bg..$red se conservan para no renombrar las reglas del stylesheet.
    """
    names = (
        ("bg", theme.bg),
        ("panel", theme.panel),
        ("panel2", theme.panel2),
        ("panel3", theme.panel3),
        ("line", theme.line),
        ("line2", theme.line2),
        ("text", theme.text),
        ("muted", theme.muted),
        ("dim", theme.dim),
        ("accent", theme.accent),
        ("green", theme.ok),
        ("orange", theme.warn),
        ("red", theme.bad),
        # Tokens del kit F2/F3 (tui-preview-spec seccion 2): $del expone el
        # token "del" del diseno y $main/$s3..$scrim completan la paleta.
        ("main", theme.main),
        ("s3", theme.s3),
        ("accw", theme.accw),
        ("accf", theme.accf),
        ("onf", theme.onf),
        ("okw", theme.okw),
        ("warnw", theme.warnw),
        ("badw", theme.badw),
        ("add", theme.add),
        ("del", theme.delete_bg),
        ("scrim", theme.scrim),
    )
    return "\n".join(f"    ${name}: {value};" for name, value in names) + "\n"


# Paleta generada desde nexo/terminal_theme.py (direccion visual v1 del Desktop).
APP_CSS = (
    _css_vars(_FACE_THEME)
    + """
    Screen { background: $bg; color: $text; }

    /* Los widgets nativos no heredan la paleta de Screen: sus defaults usan
       el tema propio de Textual, incluso con NEXO_THEME=light. Se fijan tambien
       los componentes Rich y los estados de foco/seleccion. */
    * {
        scrollbar-color: $dim;
        scrollbar-color-hover: $accent;
        scrollbar-color-active: $accent;
        scrollbar-background: $panel;
        scrollbar-background-hover: $panel;
        scrollbar-background-active: $panel;
    }
    Input, TextArea, SelectCurrent, SelectOverlay, RadioSet, RadioButton, DataTable {
        color: $text;
        background: $panel2;
        background-tint: transparent;
    }
    Input, TextArea, SelectCurrent, SelectOverlay {
        border: tall $dim;
    }
    Input:focus, TextArea:focus, Select:focus > SelectCurrent,
    SelectOverlay:focus, RadioButton:focus, RadioSet:focus {
        background-tint: transparent;
        border: tall $accent;
    }
    Input > .input--placeholder, Input > .input--suggestion { color: $dim; }
    Input > .input--cursor { color: $bg; background: $accent; }
    Input > .input--selection { color: $bg; background: $accent; }
    TextArea > .text-area--cursor, TextArea > .text-area--selection {
        color: $bg; background: $accent;
    }
    Tabs, Tab { color: $muted; background: $panel2; }
    Tab.-active, Tab:hover { color: $accent; }
    Tab:disabled { color: $dim; }
    Underline > .underline--bar { color: $accent; background: $panel2; }
    RadioButton > .toggle--button { color: $dim; background: $panel2; }
    RadioButton.-on > .toggle--button { color: $accent; background: $panel2; }
    RadioButton > .toggle--label { color: $text; background: $panel2; }
    RadioButton:focus > .toggle--label,
    RadioButton:blur:hover > .toggle--label { color: $bg; background: $accent; }
    RadioSet > RadioButton.-selected { color: $text; background: $panel2; }
    RadioSet:focus > RadioButton.-selected { color: $bg; background: $accent; }
    RadioSet:focus > RadioButton.-selected > .toggle--label {
        color: $bg; background: $accent;
    }
    SelectCurrent, SelectCurrent Static { color: $text; background: $panel2; }
    SelectCurrent > .select--arrow { color: $accent; }
    SelectOverlay > .option-list--option { color: $text; background: $panel2; }
    SelectOverlay > .option-list--option-highlighted {
        color: $bg; background: $accent;
    }
    CommandPalette { color: $text; }
    CommandPalette > Vertical { background: $panel; }
    CommandPalette #--input { background: $panel2; border: tall $accent; }
    CommandPalette > .command-palette--help-text { color: $muted; text-opacity: 100%; }
    CommandList { color: $text; background: $panel; }
    CommandList > .option-list--option { color: $text; background: $panel; }
    CommandList > .option-list--option-highlighted,
    CommandList > .option-list--option-hover { color: $text; background: $accw; }
    Button { color: $text; background: $panel3; text-opacity: 100%; }
    Button:focus { background-tint: transparent; }
    Button.-primary { color: $bg; background: $accent; }
    Button.-error { color: $bg; background: $red; }
    Button.-success { color: $bg; background: $green; }
    Button:hover { color: $text; background: $panel2; }
    Footer, FooterKey { color: $muted; background: $panel; }
    FooterKey > .footer-key--key { color: $accent; background: $panel2; }
    FooterKey > .footer-key--description { color: $muted; background: $panel; }
    FooterKey:hover, FooterKey:hover > .footer-key--key,
    FooterKey:hover > .footer-key--description { color: $bg; background: $accent; }

    #root { height: 1fr; }

    /* topbar y bottom van dockeados: el chat nunca empuja el input fuera de
       pantalla y la barra de entrada queda SIEMPRE visible. */
    #topbar {
        dock: top;
        height: 3;
        background: $panel;
        border: round $line;
        padding: 0 1;
    }
    #topbar Static { height: 1; content-align: left middle; }
    #brand { width: auto; color: $accent; text-style: bold; padding: 0 1 0 0; }
    #workspace { width: auto; color: $muted; padding: 0 1; }
    #spacer { width: 1fr; }
    /* Compactos (height 1): un Button/Static con borde propio necesita 3 filas y
       el interior util del topbar (height 3 + border) es UNA fila — con borde se
       recortan y se ven vacios (bug del ovalo vacio de la pill). */
    #model-btn { width: auto; min-width: 10; height: 1; min-height: 1; background: $panel3; color: $text; border: none; transition: background 100ms; }
    #model-btn:hover { background: $panel2; color: $accent; }
    #provider-pill { width: auto; height: 1; border: none; background: $panel3; padding: 0 1; margin: 0 1; }
    #provider-pill.online { color: $green; }
    #provider-pill.offline { color: $red; }
    #provider-pill.connecting { color: $muted; }
    /* Boton clicable, compacto igual que #model-btn (mismo bug de altura si
       llevara borde: linea 362). color: $muted (no $text) preserva la
       jerarquia visual: "modelo" sigue siendo la accion primaria del topbar. */
    #effort-bar { width: auto; min-width: 10; height: 1; min-height: 1; background: $panel3; color: $muted; border: none; transition: background 100ms; padding: 0 1; }
    #effort-bar:hover { background: $panel2; color: $accent; }

    #body { height: 1fr; min-height: 3; }

    #chat {
        width: 1fr;
        background: $panel;
        border: round $line;
        padding: 0 1;
    }
    ChatMessage { padding: 0 1; margin: 0 0 1 0; }
    MarkdownMessage.assistant { border-left: thick $accent; margin-bottom: 1; }
    ChatMessage.user { background: $panel2; }
    MarkdownMessage.draft { color: $muted; border-left: thick $line2; }
    #welcome-card { border: round $accent; padding: 1 2; margin: 0 0 1 0; color: $muted; }
    CodeBlock { background: $panel3; border: round $line2; padding: 0 1; margin: 0 0 1 0; }
    PhasePill.phase { color: $orange; text-style: italic; padding: 0 1; }

    InlineApprovalCard.inline-approval-card {
        width: 100%;
        height: auto;
        background: $panel2;
        border: round $orange;
        padding: 0 1;
        margin: 0 0 1 0;
    }
    .inline-approval-title { color: $text; text-style: bold; }
    .inline-approval-summary { color: $text; padding: 0 0 1 0; }
    .inline-approval-risk, .inline-approval-files, .inline-approval-egress { color: $muted; }
    .inline-approval-diff {
        color: $text;
        background: $panel3;
        padding: 0 1;
        margin: 1 0 0 0;
    }
    .inline-approval-note { color: $orange; padding: 1 0 0 0; }
    .inline-approval-error { color: $red; padding: 1 0 0 0; }
    .inline-approval-actions { width: 100%; height: auto; padding: 1 0 0 0; }
    .inline-approval-actions Button { width: auto; min-width: 0; margin: 0 1 0 0; }
    .inline-approval-approve { background: $green; color: $bg; }
    .inline-approval-reject { background: $red; color: $bg; }
    .inline-approval-open { background: $accent; color: $bg; }
    .inline-approval-actions Button:hover { background: $panel3; color: $text; }

    #sidebar {
        width: 40;
        background: $panel;
        border: round $line;
    }

    /* CAUSA RAIZ del "input cortado": height fija 3 + border propio dejaba UNA
       fila interior y el Input/Button nativos necesitan 3 (traen su borde) →
       quedaban recortados (ranura fina + boton sin texto). height: auto deja al
       Input ser el protagonista con su altura natural. */
    #bottom { dock: bottom; height: auto; }
    #inputbar { height: auto; background: $panel; padding: 0 1; }
    #prompt { width: 1fr; border-title-color: $text; border-title-background: $panel2; }

    #strict-box, #exit-box {
        width: 60;
        height: auto;
        background: $panel;
        border: round $accent;
        padding: 1 2;
    }
    #exit-box { border: round $red; }
    #exit-title { text-style: bold; padding: 0 0 1 0; }
    #exit-buttons { height: auto; margin: 1 0 0 0; }
    #exit-buttons Button { margin: 0 2 0 0; }
    #strict-box { border: round $orange; }
    #strict-token { color: $orange; text-style: bold; padding: 1 0; }
    #strict-error { color: $red; }
    /* Indicador PROACTIVO de "ocupado": #root.busy se alterna en _set_busy
       (unico punto de escritura de self._busy). Marca SOLO los controles que
       RECHAZAN con _notify_busy() durante un turno -- el compositor queda
       fuera a proposito: encolan durante busy, no rechazan (ver Q-D).
       La cursiva conserva AA; reducir opacity mezclaba texto y superficie
       hasta dejar las acciones de aprobacion por debajo de 2:1. */
    #root.busy #model-btn,
    #root.busy #effort-bar {
        opacity: 1;
        text-style: italic;
    }
    """
    + KIT_CSS
    + SHELL_CSS
)
