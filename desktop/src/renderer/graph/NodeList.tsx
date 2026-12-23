// Lista lateral de nodos: virtualizada (altura fija 30 px) y navegable con teclado. Es la
// alternativa accesible al lienzo: un listbox de seleccion unica donde las flechas,
// Inicio/Fin y RePag/AvPag mueven la seleccion y el inspector la sigue.
import { useVirtualizer } from "@tanstack/react-virtual";
import { memo, useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import type { NodeRelation } from "./graphLogic";
import type { GraphNodeData } from "./model";

export const ROW_HEIGHT = 30;
const PAGE = 10;

export interface NodeListProps {
  readonly items: readonly GraphNodeData[];
  readonly selectedId: string | null;
  readonly relation: ReadonlyMap<string, NodeRelation>;
  readonly colorOf: (node: GraphNodeData) => string;
  readonly onSelect: (id: string) => void;
  readonly label: string;
}

interface RowProps {
  readonly node: GraphNodeData;
  readonly id: string;
  readonly index: number;
  readonly total: number;
  readonly selected: boolean;
  readonly relation: NodeRelation | undefined;
  readonly color: string;
  readonly top: number;
  readonly onSelect: (id: string) => void;
}

const Row = memo(function Row({ node, id, index, total, selected, relation, color, top, onSelect }: RowProps) {
  const { t } = useTranslation("graph");
  const relationLabel = relation && relation !== "dim" ? t(`nodes.relation.${relation}`) : null;
  return (
    <div
      id={id}
      role="option"
      aria-selected={selected}
      aria-posinset={index + 1}
      aria-setsize={total}
      className={`gl-row${selected ? " on" : ""}${relation ? ` rel-${relation}` : ""}`}
      style={{ transform: `translateY(${top}px)`, height: ROW_HEIGHT }}
      title={node.path}
      onClick={() => onSelect(node.id)}
    >
      <span className="dot" style={{ background: color }} aria-hidden="true" />
      <span className="ttl mono">{node.name}</span>
      {node.kind === "test" ? <span className="tag">{t("nodes.kind.test")}</span> : null}
      {relationLabel ? <span className="gl-rel" title={relationLabel}><span className="sr">{relationLabel}</span></span> : null}
    </div>
  );
});

export function NodeList({ items, selectedId, relation, colorOf, onSelect, label }: NodeListProps) {
  const base = useId().replace(/:/g, "-");
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  const virtualizer = useVirtualizer({
    count: items.length,
    getScrollElement: () => scrollEl,
    estimateSize: () => ROW_HEIGHT,
    overscan: 8,
    getItemKey: (index) => items[index].id,
  });
  const selectedIndex = selectedId === null ? -1 : items.findIndex((node) => node.id === selectedId);
  const lastScrolled = useRef<string | null>(null);

  // La seleccion hecha desde el lienzo o el inspector tambien se trae a la vista.
  useEffect(() => {
    if (selectedIndex < 0 || lastScrolled.current === selectedId) return;
    lastScrolled.current = selectedId;
    virtualizer.scrollToIndex(selectedIndex, { align: "auto" });
  }, [selectedId, selectedIndex, virtualizer]);

  const move = (to: number) => {
    if (items.length === 0) return;
    const index = Math.min(items.length - 1, Math.max(0, to));
    virtualizer.scrollToIndex(index, { align: "auto" });
    lastScrolled.current = items[index].id;
    onSelect(items[index].id);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const current = selectedIndex < 0 ? 0 : selectedIndex;
    switch (event.key) {
      case "ArrowDown": move(selectedIndex < 0 ? 0 : current + 1); break;
      case "ArrowUp": move(selectedIndex < 0 ? 0 : current - 1); break;
      case "PageDown": move(current + PAGE); break;
      case "PageUp": move(current - PAGE); break;
      case "Home": move(0); break;
      case "End": move(items.length - 1); break;
      default: return;
    }
    event.preventDefault();
  };

  const optionId = (index: number) => `${base}-opt-${index}`;
  return (
    <div
      ref={setScrollEl}
      className="gl-list"
      role="listbox"
      aria-label={label}
      tabIndex={0}
      aria-activedescendant={selectedIndex >= 0 ? optionId(selectedIndex) : undefined}
      onKeyDown={onKeyDown}
    >
      <div className="gl-space" style={{ height: virtualizer.getTotalSize() }}>
        {virtualizer.getVirtualItems().map((item) => {
          const node = items[item.index];
          return (
            <Row
              key={item.key}
              node={node}
              id={optionId(item.index)}
              index={item.index}
              total={items.length}
              selected={item.index === selectedIndex}
              relation={relation.get(node.id)}
              color={colorOf(node)}
              top={item.start}
              onSelect={onSelect}
            />
          );
        })}
      </div>
    </div>
  );
}
