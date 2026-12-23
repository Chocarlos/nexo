"""Layout del shell con los tokens comunes del diseno aprobado."""

SHELL_CSS = """
#topbar { dock: none; height: 1; border: none; padding: 0 1; }
#workspace { max-width: 18; }
#conversation-title { width: 1fr; min-width: 6; color: $text; }
#model-btn { max-width: 22; min-width: 6; }
#effort-bar { max-width: 23; }
#inbox-count { width: auto; min-width: 5; height: 1; min-height: 1; border: none; padding: 0 1; }
#navigation { dock: none; height: 1; background: $panel; }
.nav-item { width: auto; min-width: 0; height: 1; min-height: 1; border: none; padding: 0 1; background: $panel; color: $muted; }
.nav-item.selected { background: $accw; color: $accent; text-style: bold; }
.nav-item:focus, #topbar Button:focus { color: $bg; background: $accent; text-style: bold underline; }
#compact-navigation { display: none; width: 1fr; height: 1; color: $dim; }
#sections { width: 1fr; height: 1fr; }
.terminal-section { width: 1fr; height: 1fr; background: $main; }
.section-title { height: 2; padding: 0 2; color: $text; text-style: bold; }
.section-state { height: auto; padding: 0 2; color: $muted; }
.state-error { color: $red; }
#chat { background: $main; height: 1fr; border: none; padding: 0 2; }
#sidebar { overflow-y: auto; width: 34; height: 1fr; border: none; border-left: solid $line2; padding: 0 1; background: $panel; }
.context-heading { height: auto; margin-top: 1; color: $muted; text-style: bold; }
#context-mission, #context-approval, #context-processes { height: auto; color: $text; }
#context-approval { color: $orange; }
#body { layers: content context; }
.overlay-layout .nav-item { padding: 0 1 0 0; }
.overlay-layout #workspace { max-width: 13; }
.overlay-layout #sidebar { layer: context; overlay: screen; dock: right; }
.narrow-layout #sidebar { width: 100%; max-height: 9; dock: bottom; }
.narrow-layout #workspace, .narrow-layout #effort-bar { display: none; }
.narrow-layout #provider-pill { width: 3; margin: 0; padding: 0; }
.narrow-layout #compact-navigation { display: block; }
.narrow-layout #model-btn { max-width: 18; }
#composer-actions { height: auto; }
#composer-actions Button { height: 1; min-height: 1; width: auto; min-width: 0; border: none; padding: 0 1; }
#shell-footer { height: 1; background: $panel; }
#context-shortcuts { width: 1fr; height: 1; color: $muted; }
#runtime-state { width: auto; max-width: 24; height: 1; color: $muted; }
#confirm-action-box { width: 90%; max-width: 70; height: auto; border: round $red; background: $panel; padding: 1 2; }
#confirm-action-box Static, #confirm-action-box Horizontal { height: auto; }
"""
