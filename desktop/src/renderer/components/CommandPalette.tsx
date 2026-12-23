import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import type { PublicCommandDescriptor } from "./experienceTypes";

interface RankedCommand {
  readonly command: PublicCommandDescriptor;
  readonly score: number;
  readonly order: number;
}

function subsequenceScore(needle: string, haystack: string): number | null {
  let cursor = 0;
  let gaps = 0;
  for (const character of needle) {
    const found = haystack.indexOf(character, cursor);
    if (found < 0) return null;
    gaps += found - cursor;
    cursor = found + 1;
  }
  return 30 - gaps;
}

export function commandQuery(text: string): string | null {
  return /^\/[^\s/]*$/.test(text) ? text.slice(1).toLocaleLowerCase("es") : null;
}

export function filterPublicCommands(
  commands: readonly PublicCommandDescriptor[],
  query: string,
  limit = 8,
): readonly PublicCommandDescriptor[] {
  const needle = query.trim().toLocaleLowerCase("es");
  const ranked: RankedCommand[] = [];

  commands.forEach((command, order) => {
    if (!command.available) return;
    const name = command.name.replace(/^\//, "").toLocaleLowerCase("es");
    const searchable = [name, ...command.keywords, command.description]
      .join(" ")
      .toLocaleLowerCase("es");
    let score = 1;
    if (needle) {
      if (name === needle) score = 100;
      else if (name.startsWith(needle)) score = 80 - (name.length - needle.length);
      else if (searchable.includes(needle)) score = 55 - searchable.indexOf(needle);
      else {
        const fuzzy = subsequenceScore(needle, searchable);
        if (fuzzy === null) return;
        score = fuzzy;
      }
    }
    ranked.push({ command, score, order });
  });

  return ranked
    .sort((left, right) => right.score - left.score || left.order - right.order || left.command.name.localeCompare(right.command.name))
    .slice(0, limit)
    .map(({ command }) => command);
}

export interface CommandPaletteProps {
  readonly id: string;
  readonly commands: readonly PublicCommandDescriptor[];
  readonly query: string;
  readonly activeIndex: number;
  readonly onActivate: (index: number) => void;
  readonly onSelect: (command: PublicCommandDescriptor) => void;
}

export function CommandPalette({
  id,
  commands,
  query,
  activeIndex,
  onActivate,
  onSelect,
}: CommandPaletteProps) {
  const { t } = useTranslation("conversation");
  const visible = filterPublicCommands(commands, query);
  const optionRefs = useRef<Array<HTMLButtonElement | null>>([]);

  useEffect(() => {
    optionRefs.current[activeIndex]?.scrollIntoView?.({ block: "nearest" });
  }, [activeIndex, query, visible.length]);

  if (visible.length === 0) {
    return (
      <div id={id} className="cmp-palette cmp-palette--empty" role="listbox" aria-label={t("composer.palette.label")}>
        {t(query.trim() && commands.some((command) => command.available) ? "composer.palette.noMatch" : "composer.palette.empty")}
      </div>
    );
  }

  return (
    <div id={id} className="cmp-palette" role="listbox" aria-label={t("composer.palette.label")}>
      {visible.map((command, index) => {
        const optionId = `${id}-option-${index}`;
        return (
          <button
            id={optionId}
            ref={(element) => {
              optionRefs.current[index] = element;
            }}
            key={command.name}
            type="button"
            role="option"
            tabIndex={-1}
            aria-selected={index === activeIndex}
            className={`cmp-opt${index === activeIndex ? " is-active" : ""}`}
            onMouseDown={(event) => event.preventDefault()}
            onMouseEnter={() => onActivate(index)}
            onClick={() => onSelect(command)}
          >
            <span className="cmp-opt__head">
              <code>{command.name}</code>
              <span>{command.description}</span>
            </span>
            <span className="cmp-opt__meta meta">
              {t("composer.palette.usage", { usage: command.usage })}
              {" · "}
              {command.arguments.length > 0
                ? t("composer.palette.args", { args: command.arguments.join(", ") })
                : t("composer.palette.noArgs")}
            </span>
          </button>
        );
      })}
    </div>
  );
}
