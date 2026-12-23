// Marca de Nexo (geometria canonica de assets/brand/nexo-mark.svg). Los iconos de la
// interfaz salen de ui/Icon (ICON_PATHS); aqui solo vive la marca.
import type { ImgHTMLAttributes } from "react";
import brandMarkUrl from "../../../assets/brand/nexo-mark.svg";

type BrandMarkProps = Omit<ImgHTMLAttributes<HTMLImageElement>, "src">;

export function BrandMark({ alt = "", draggable = false, ...props }: BrandMarkProps) {
  return <img {...props} src={brandMarkUrl} alt={alt} draggable={draggable} />;
}
