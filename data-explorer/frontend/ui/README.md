# @washu-tag/scout-ui

The tokens and shared components of Scout's research apps, as one stylesheet: `base.css`. Data
Explorer loads it, and so can a Pluggable App that wants the same look.

## Loading it

Import it before the app's own stylesheet:

```ts
import '@washu-tag/scout-ui/base.css';
import './style.css';
```

The fonts are the app's to load: Geist and Geist Mono.

Data Explorer imports it by relative path, `../ui/base.css`.

## Releases

Each Scout release attaches the package to its GitHub Release as
`washu-tag-scout-ui-X.Y.Z.tgz`. An app outside this repository installs it by that URL. The
`0.0.0` in `package.json` is a placeholder that the release replaces when it packs the package.

## Class names

The class names in `base.css` are shared, so a rename is a breaking change for the apps that load
it.

The guide for apps outside this repository is `docs/source/customize/shared-stylesheet.md`.
