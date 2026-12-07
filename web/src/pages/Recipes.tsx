import { useEffect, useLayoutEffect, useMemo, useState } from 'preact/hooks';
import type { Recipe } from '../lib/api';
import { useData } from '../lib/data';
import { recipePath, sourceOf } from '../lib/recipe';
import { averageStars, starsText } from '../lib/cooked';
import { load, save } from '../lib/storage';
import { queryWords, searchScore } from '../lib/search';
import { hasOwnEmoji, tagStyle } from '../lib/tiles';
import { categories } from '../lib/categories';
import { BOTH, FAVORITE_STARS, favoriteStars, favorites } from '../lib/favorites';
import { RecipeImage } from '../components/RecipeImage';
import { AufklappenIcon, KachelnIcon, KreuzIcon, ListeIcon, PlusIcon, SucheIcon } from '../components/icons';

type View = 'kacheln' | 'liste';
type Sort = 'neu' | 'name' | 'bewertung' | 'gekocht';
const SORTS = ['neu', 'name', 'bewertung', 'gekocht'] as const;
const SORT_LABEL: Record<Sort, string> = {
  neu: 'Neu hinzugefügt', name: 'Name', bewertung: 'Bewertung', gekocht: 'Zuletzt gekocht',
};

function compare(sort: Sort): (a: Recipe, b: Recipe) => number {
  const newest = (a: Recipe, b: Recipe) => (b.created || '').localeCompare(a.created || '');
  if (sort === 'name') return (a, b) => a.name.localeCompare(b.name, 'de');
  // Unrated and never cooked come last, newest first among them.
  if (sort === 'bewertung') return (a, b) => (averageStars(b) ?? -1) - (averageStars(a) ?? -1) || newest(a, b);
  if (sort === 'gekocht') return (a, b) => (b.last_cooked || '').localeCompare(a.last_cooked || '') || newest(a, b);
  return newest;
}

/** Whose stars a card shows: the average, or one person's (or both) in their favourites. */
type StarsOf = (recipe: Recipe) => number | null;

/** "★ 4,5" when rated: quiet proof for the order by rating. */
function StarsBadge({ recipe, starsOf = averageStars }: { recipe: Recipe; starsOf?: StarsOf }) {
  const stars = starsOf(recipe);
  return stars === null ? null : <span class="kg-sterne-klein">{starsText(stars)}</span>;
}

/** The "Bewertungen" chip, after "Favoriten" (the tag): by stars, one person's or everyone's. */
const RATINGS = 'bewertungen';

/** Search, filters and scroll position survive a visit to a recipe page and back. */
const remembered = { query: '', selected: [] as string[], scrollY: 0, whose: '' };

/** Open the overview with this search, e.g. from the search on Heute. */
export function searchInRecipes(query: string): void {
  remembered.query = query;
  remembered.selected = [];
  remembered.scrollY = 0;
}

/** Open the overview filtered by one chip, e.g. a category on Heute. */
export function filterRecipesBy(key: string): void {
  remembered.query = '';
  remembered.selected = [key];
  remembered.scrollY = 0;
}

type Chip = { key: string; label: string; emoji?: string; matches: (r: Recipe) => boolean };

function buildChips(recipes: Recipe[], withRatings: boolean): Chip[] {
  const count = (values: string[]) => {
    const counts = new Map<string, number>();
    for (const value of values) counts.set(value, (counts.get(value) || 0) + 1);
    return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'de'));
  };
  // The categories of Heute first, in their order; they cover their tags ("Italian" under "Italienisch").
  const fixed = categories(recipes);
  const covered = new Set(fixed.flatMap((c) => c.tags));
  const tags = count(recipes.flatMap((r) => r.tags).filter((t) => !covered.has(t))).map(([tag]) => ({
    key: `tag:${tag}`,
    label: tag,
    emoji: hasOwnEmoji(tag) ? undefined : tagStyle(tag)?.chip,
    matches: (r: Recipe) => r.tags.includes(tag),
  }));
  // Cookbooks and sources only when at least two recipes share them.
  const origins = count(recipes.flatMap((r) => r.origin))
    .filter(([, n]) => n >= 2)
    .map(([origin]) => ({
      key: `origin:${origin}`,
      label: origin,
      matches: (r: Recipe) => r.origin.includes(origin),
    }));
  const own: Chip[] = fixed.map(({ key, label, emoji, matches }) => ({ key, label, emoji, matches }));
  if (withRatings) {
    // The list by stars; it has its own order and switch, so it matches everything here.
    const after = own.findIndex((c) => c.key === 'kategorie:Favoriten');
    own.splice(after < 0 ? own.length : after + 1, 0, { key: RATINGS, label: 'Bewertungen', emoji: '⭐', matches: () => true });
  }
  return [...own, ...tags, ...origins];
}

function RecipeCard({ recipe, starsOf }: { recipe: Recipe; starsOf?: StarsOf }) {
  const tag = recipe.tags.map(tagStyle).find(Boolean);
  return (
    <a class="kg-karte" href={recipePath(recipe)}>
      <RecipeImage recipe={recipe} size="karte">
        {tag && (
          <div class="kg-bild-oben kg-tags">
            <span class={`kg-tag ${tag.className}`}>{tag.label}</span>
          </div>
        )}
      </RecipeImage>
      <span class="titel-karte">{recipe.name}</span>
      <span class="quelle kg-karte-quelle">{sourceOf(recipe)} <StarsBadge recipe={recipe} starsOf={starsOf} /></span>
    </a>
  );
}

export function RecipeRow({ recipe, starsOf }: { recipe: Recipe; starsOf?: StarsOf }) {
  return (
    <li>
      <a class="kg-zeile" href={recipePath(recipe)}>
        <RecipeImage recipe={recipe} size="liste" />
        <span class="kg-zeile-text">
          <span class="titel-karte">{recipe.name}</span>
          <span class="meta">{sourceOf(recipe)} <StarsBadge recipe={recipe} starsOf={starsOf} /></span>
        </span>
      </a>
    </li>
  );
}

export function RecipesRoute() {
  return <RecipesPage recipes={useData().recipes} />;
}

export function RecipesPage({ recipes }: { recipes: Recipe[] }) {
  const { me, people, cookedSupported } = useData();
  const sorts = SORTS.filter((s) => (s === 'bewertung' ? people.length > 0 : s === 'gekocht' ? cookedSupported : true));
  const [query, setQuery] = useState(remembered.query);
  const [selected, setSelected] = useState<string[]>(remembered.selected);

  useEffect(() => {
    remembered.query = query;
    remembered.selected = selected;
  }, [query, selected]);

  useLayoutEffect(() => {
    window.scrollTo(0, remembered.scrollY);
    return () => {
      remembered.scrollY = window.scrollY;
    };
  }, []);
  const [view, setView] = useState<View>(() => load('ansicht', ['kacheln', 'liste'] as const, 'kacheln'));
  const [sort, setSort] = useState<Sort>(() => load('sortierung', SORTS, 'neu'));

  const rated = people.length > 0 && recipes.some((r) => Object.keys(r.ratings ?? {}).length > 0);
  const chips = useMemo(() => buildChips(recipes, rated), [recipes, rated]);

  // "Bewertungen": whose list, remembered while the app is open. "Beide" first, unless it is empty.
  const ratedFavorites = people.length > 0 && selected.includes(RATINGS);
  const lists = people.length > 1 ? [...people, BOTH] : people;
  const [whose, setWhose] = useState(() => {
    if (lists.includes(remembered.whose)) return remembered.whose;
    if (lists.includes(BOTH) && favorites(recipes, BOTH, people).length > 0) return BOTH;
    return people.includes(me.name) ? me.name : lists[0] ?? BOTH;
  });
  const chooseWhose = (next: string) => {
    setWhose(next);
    remembered.whose = next;
  };
  const starsOf: StarsOf | undefined = ratedFavorites ? (r) => favoriteStars(r, whose, people) : undefined;

  const words = useMemo(() => queryWords(query), [query]);
  const searching = words.length > 0;

  const shown = useMemo(() => {
    if (ratedFavorites) {
      // Best rated first; a search only narrows the list.
      const list = favorites(recipes, whose, people);
      return searching ? list.filter((r) => searchScore(r, words) > 0) : list;
    }
    const active = chips.filter((chip) => selected.includes(chip.key));
    const bySort = compare(sorts.includes(sort) ? sort : 'neu');
    const list = recipes
      .filter((r) => active.every((chip) => chip.matches(r)))
      .map((recipe) => ({ recipe, score: searching ? searchScore(recipe, words) : 1 }))
      .filter((hit) => hit.score > 0);
    // While searching, the best matches come first; the chosen order only breaks ties.
    return list.sort((a, b) => b.score - a.score || bySort(a.recipe, b.recipe)).map((hit) => hit.recipe);
  }, [recipes, words, searching, selected, chips, sort, sorts.join(), ratedFavorites, whose, people.join()]);

  const chooseView = (next: View) => {
    setView(next);
    save('ansicht', next);
  };
  const toggleSort = () => {
    const next: Sort = sorts[(sorts.indexOf(sort) + 1) % sorts.length];
    setSort(next);
    save('sortierung', next);
  };
  // Recipes with a link but no photo: their photo can be fetched on "Fotos nachholen".
  const withoutPhoto = useMemo(() => recipes.filter((r) => !r.image && r.source_url).length, [recipes]);

  // One filter at a time: a tap selects it, a second tap shows all again.
  const toggleChip = (key: string) => setSelected((current) => (current.includes(key) ? [] : [key]));

  return (
    <main class="page rezepte-mit-knopf">
      <header class="page-header">
        <h1 class="titel-seite">Rezepte</h1>
        <p class="text-klein page-summary" aria-live="polite">
          {shown.length === recipes.length ? `${recipes.length} Rezepte` : `${shown.length} von ${recipes.length} Rezepten`}
          {withoutPhoto > 0 && (
            <> · <a class="rezepte-fotos-link" href="/rezepte/fotos">{withoutPhoto} ohne Foto</a></>
          )}
        </p>
      </header>

      <div class="page-pad">
        <label class="kg-search" for="suche">
          <SucheIcon />
          <span class="kg-sr">Rezepte durchsuchen</span>
          <input id="suche" type="search" placeholder="Name oder Zutat, z. B. Kürbis" value={query}
            onInput={(e) => setQuery((e.target as HTMLInputElement).value)} autocomplete="off" />
          {query && (
            <button type="button" class="search-clear" aria-label="Suche leeren" onClick={() => setQuery('')}>
              <KreuzIcon size={18} />
            </button>
          )}
        </label>
      </div>

      {chips.length > 0 && (
        <div class="kg-chips chips-row" role="group" aria-label="Kategorien">
          <button type="button" class="kg-chip" aria-pressed={selected.length === 0} onClick={() => setSelected([])}>
            Alle
          </button>
          {chips.map((chip) => (
            <button type="button" class="kg-chip" key={chip.key} aria-pressed={selected.includes(chip.key)}
              onClick={() => toggleChip(chip.key)}>
              {chip.emoji && <span aria-hidden="true">{chip.emoji}</span>}
              {chip.label}
            </button>
          ))}
        </div>
      )}

      {ratedFavorites && lists.length > 1 && (
        <div class="page-pad">
          <div class="kg-seg favoriten-wer" role="group" aria-label="Wessen Bewertungen">
            {lists.map((name) => (
              <button type="button" key={name} aria-pressed={whose === name} onClick={() => chooseWhose(name)}>
                {name}
              </button>
            ))}
          </div>
        </div>
      )}

      <div class="page-pad toolbar">
        {ratedFavorites ? (
          <p class="sort-button">Ab {FAVORITE_STARS} Sternen, beste zuerst</p>
        ) : searching ? (
          <p class="sort-button">Beste Treffer zuerst</p>
        ) : (
          <button type="button" class="sort-button" onClick={toggleSort}>
            <span class="meta">Sortiert nach</span>
            {SORT_LABEL[sorts.includes(sort) ? sort : 'neu']}
            <AufklappenIcon size={18} />
          </button>
        )}
        <div class="kg-seg" role="group" aria-label="Ansicht">
          <button type="button" aria-pressed={view === 'kacheln'} aria-label="Kachelansicht" onClick={() => chooseView('kacheln')}>
            <KachelnIcon size={20} />
          </button>
          <button type="button" aria-pressed={view === 'liste'} aria-label="Listenansicht" onClick={() => chooseView('liste')}>
            <ListeIcon size={20} />
          </button>
        </div>
      </div>

      {shown.length === 0 ? (
        <p class="page-pad empty">
          {ratedFavorites && !searching
            ? whose === BOTH
              ? `Noch nichts, was ihr ${people.length === 2 ? 'beide' : 'alle'} mit mindestens ${FAVORITE_STARS} Sternen bewertet habt.`
              : `Noch nichts, was ${whose} mit mindestens ${FAVORITE_STARS} Sternen bewertet hat.`
            : 'Nichts gefunden. Probier einen anderen Begriff oder weniger Filter.'}
        </p>
      ) : view === 'kacheln' ? (
        <div class="kg-raster page-pad">
          {shown.map((r) => <RecipeCard recipe={r} key={r.id} starsOf={starsOf} />)}
        </div>
      ) : (
        <ul class="kg-liste page-pad">
          {shown.map((r) => <RecipeRow recipe={r} key={r.id} starsOf={starsOf} />)}
        </ul>
      )}
      <a class="kg-fab rezepte-neu" href="/rezepte/neu" aria-label="Rezept hinzufügen">
        <PlusIcon size={28} />
      </a>
    </main>
  );
}
