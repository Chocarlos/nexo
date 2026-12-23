// Borrador en vivo: texto de tokens (draft_seq actual) con un caret parpadeante.
// Se renderiza como texto plano con espacios preservados (white-space: pre-wrap
// via .cv-stream) para no romper el layout con markdown a medio cerrar; el
// markdown completo se aplica solo al mensaje autoritativo.
interface Props {
  text: string;
}

export function TokenStream({ text }: Props) {
  return (
    <span className="cv-stream">
      {text}
      <span className="cv-caret" aria-hidden="true" />
    </span>
  );
}
