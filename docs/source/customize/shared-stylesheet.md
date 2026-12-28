# The Shared Stylesheet

Scout's research apps take their colors, type and interface parts from one stylesheet,
`base.css`, published as the npm package `@washu-tag/scout-ui`. Data Explorer loads it.
An app you build for Scout can load it too, so its buttons, tables, drawers and dialogs
match the apps beside it on the launchpad.

It is a stylesheet and nothing else: class names and CSS custom properties, with no
JavaScript. It works with any framework, or with none.

## Install it

Each Scout release attaches the package to its GitHub Release as
`washu-tag-scout-ui-X.Y.Z.tgz`. Install it by that address, with the release you build
against in place of `X.Y.Z`:

```bash
npm install https://github.com/washu-tag/scout/releases/download/vX.Y.Z/washu-tag-scout-ui-X.Y.Z.tgz
```

Where your build can't reach GitHub, keep the file in your repository and install it by
path:

```bash
npm install ./vendor/washu-tag-scout-ui-X.Y.Z.tgz
```

## Load it

Import it before your app's own stylesheet, so your rules come later:

```ts
import '@washu-tag/scout-ui/base.css';
import './style.css';
```

The stylesheet names the fonts Geist and Geist Mono and does not ship them. Load them in
your app, for example from the `@fontsource/geist` and `@fontsource/geist-mono`
packages, in weights 400, 500, 600 and 700 for Geist and 400 and 500 for Geist Mono.
Without them the text falls back to the system font.

## The frame

A page is the app bar over its content. The bar stays in place and the content scrolls
under it:

```html
<div class="shell">
  <div class="app">
    <header class="topbar">
      <div class="crumbs">
        <h1 class="crumb home cur">
          <span class="tile t-violet"><!-- your chip's icon, inline SVG --></span>
          <span class="lbl">My App</span>
        </h1>
      </div>
      <button class="btn primary" type="button">New review</button>
    </header>
    <main class="page">
      <div class="wrap">
        <!-- the page's content -->
      </div>
    </main>
  </div>
</div>
```

`.topbar` is the bar of [the app bar standard](launchpad-app-bar.md). A page that lays
out its own panes, each with its own scroll, uses `page-fill` in place of `page` and
`wrap`.

## Colors

Use the stylesheet's custom properties, not color values, in your own rules. The
stylesheet redefines them under `prefers-color-scheme: dark`, so your rules follow the
person's theme with nothing more to write.

| Property        | Used for                                         |
| --------------- | ------------------------------------------------ |
| `--ground`      | The background behind the content                |
| `--bar`         | The bar, panels, dialogs and other surfaces      |
| `--ink`         | Text                                             |
| `--ink-2`       | Secondary text                                   |
| `--muted`       | Labels, hints and other quiet text               |
| `--line`        | Borders                                          |
| `--hover`       | The background of a row or item under the pointer |
| `--sel`         | The background of a selected row                 |
| `--accent`      | The focus ring, and a filter or page that is on  |
| `--btn`         | The main action's button                         |
| `--gut`         | The page's side padding                          |
| `--font`        | The text font                                    |
| `--mono`        | The font for identifiers                         |

### Tones

A tone is one of the launchpad's colors: `indigo`, `emerald`, `amber`, `violet`,
`cyan`, `rose`, `orange` or `slate`. They are the tones a chip names (see
[icons and tones](launchpad-chips.md#icons-and-tones)). The class `t-<tone>` on a part
that takes a tone, such as a tile or a pill, colors it:

```html
<span class="pill t-emerald">Ready</span>
<span class="pill t-amber">Awaiting approval</span>
```

Each tone is also four properties, for your own rules: `--<tone>-bg`, `--<tone>-line`,
`--<tone>-ink` and `--<tone>-text`.

## Parts

Each part is a class on plain HTML. `base.css` is the reference for a part's markup and
its variants, and Data Explorer's source shows each one in use.

| Class                                         | Part                                                              |
| --------------------------------------------- | ----------------------------------------------------------------- |
| `btn`, with `primary`, `ghost`, `danger`, `sm`, `icon` | A button                                                 |
| `pill`                                        | A status, in a tone                                               |
| `chips`, `chip`                               | Filters that turn on and off                                      |
| `seg`                                         | A row of tabs, one of them on                                     |
| `field`, `label`                              | A text input, a select or a textarea, and its label               |
| `panel`                                       | A card that groups content                                        |
| `kv`                                          | A list of names and their values                                  |
| `stats`, `stat`                               | A few figures side by side                                        |
| `tbl`, with `fill` and `dense`                | A table, one that fills its pane under a fixed head, a compact one |
| `pager`                                       | Numbered pages under a table                                      |
| `notice`                                      | A message in the page, with an optional action                    |
| `modal-wrap`, `modal`, `modal-h`, `modal-b`, `modal-f` | A dialog: its head, its body, which scrolls, and its buttons |
| `drawer`, `drawer-h`, `drawer-b`, `drawer-f`  | A drawer at the page's right edge, in the same three parts        |
| `split`, `dock`                               | A list with a drawer docked beside it                             |
| `toast`                                       | A short confirmation at the bottom of the window                  |
| `menu`, `menu-item`                           | A menu of actions                                                 |
| `steps`                                       | Steps down a rail, with what happened under each                  |
| `tbar`                                        | A bar in segments, each in a tone                                 |
| `empty`                                       | What a page shows when it has nothing to list                     |
| `skel`, `busy`, `reading`                     | Loading: placeholders, dimmed content, a line of text             |
| `mono`, `num`, `muted`, `trunc`, `sr`         | Identifiers, figures, quiet text, text cut short, text for screen readers only |

## Your own rules

- Keep your app's rules in your own stylesheet, under class names the shared one doesn't
  use. Before adding a class, check whether `base.css` already has the part.
- Don't redefine a shared class to change how it looks everywhere. Add a class of your
  own beside it.

## Upgrades

The class names and custom properties are shared, so a rename or a removal is a
breaking change for every app that loads the stylesheet. Your app keeps the version it
installed until you install another. Read a release's notes before moving to its
package.
