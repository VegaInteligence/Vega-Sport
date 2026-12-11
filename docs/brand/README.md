# Identité Vega

Le logo est un astérisque. Avec le nom, il s’écrit « Vega* » : le mot en EB Garamond, suivi de l’astérisque. Il a été choisi le 24 novembre 2026 pour aller avec le film de présentation, à la place de l’étoile à traînée (après un premier choix, le même jour, de « Vega. » avec un point).

## Le logo

- **L’astérisque** : six pétales dessinés pour Vega (ce n’est pas le signe de la police), un seul tracé fermé. C’est le logo : il s’emploie seul dans l’en-tête et là où la place manque (icônes, écran de chargement, photo de profil). « Astérisque » veut dire « petite étoile », et le signe renvoie à la note : la preuve.
- **Seul**, ses pétales sont un peu plus pleins qu’à côté des lettres, et il occupe 58 % de la hauteur de son carré. À 48 px et en dessous, un dessin plus plein encore, à 76 % du carré.
- **Le mot** : « Vega », lettres EB Garamond (licence SIL OFL 1.1), graisse 560, suivi de l’astérisque. Le diamètre A de l’astérisque vaut 0,48 fois la hauteur du V ; son sommet est à la hauteur du V et il se place à 0,18 A de la dernière lettre.
- **Le produit** : en petit dessous, en italique, sous « Ve » et à gauche de la boucle du g : « Vega* » avec « Sport ». Dans un texte, on écrit Vega Sport, sans l’astérisque.
- **Deux couleurs, rien d’autre** : nuit `#07080B` et ivoire `#F4F1EA`. Pas de dégradé, pas de halo, pas de bleu dans le logo.
- **Autour** : une marge d’un demi-A sur chaque côté ; 64 px de large au minimum pour le mot, l’astérisque seul en dessous.

## Les fichiers

| Où | Quoi |
| --- | --- |
| [`public/branding/vega/`](../../dashboard/frontend/public/branding/vega/) | `logo-dark.svg` et `logo-light.svg` (« Vega* » avec « Sport » dessous, ivoire et nuit), `symbol-*.svg` (l’astérisque seul), `icon-*.svg` et `favicon.svg` (l’astérisque sur son carré), `share-1200x630.jpg` (l’image de partage). `banner-*.svg` sont les bannières « Vega Intelligence » d’avant l’astérisque, en dégradé bleu, qu’aucune page n’emploie |
| [`public/`](../../dashboard/frontend/public/) | `favicon.ico` et `apple-touch-icon.png` : les adresses que les navigateurs demandent d’eux-mêmes. `favicon.svg`, `android-chrome-*.png` et `og-image.png` y sont aussi, mais le site ne les sert pas : [`proxy.js`](../../dashboard/frontend/proxy.js) ne les laisse pas passer, et elles répondent 404 (10 décembre 2026) |
| [`src/brand-mark.js`](../../dashboard/frontend/src/brand-mark.js) | les tracés du mot et de l’astérisque seul, pour ce que le serveur dessine (icônes d’application, images de partage des pages, images de rapport), pour l’écran de chargement et pour l’astérisque qui suit certains titres ([`BrandAsterisk.jsx`](../../dashboard/frontend/src/components/BrandAsterisk.jsx)) |
| [`vega/`](vega/) | le jeu complet : l’astérisque seul, « Vega* », « Vega* » avec « Sport » et les icônes, en ivoire et en nuit |

Les couleurs du logo sont aussi des jetons : `--vega-night` et `--vega-ivory` ([`brand-tokens.css`](../../dashboard/frontend/src/brand-tokens.css)).

## Sur le site

- **En-tête** : l’astérisque seul, à toutes les largeurs ([`SiteHeader.jsx`](../../dashboard/frontend/src/components/SiteHeader.jsx), `.brand-mark` dans `styles.css`). Il fait un tour sur lui-même quand on clique dessus. Sur téléphone, loin de la racine d’un onglet, le bouton retour prend sa place (`.topbar.is-detail` dans `app-shell.css`). Avant la pull request #114 (24 novembre 2026), le mot avec « Sport » dessous s’y affichait à partir de 1120 px de large.
- **Pied de page** : le mot avec « Sport » dessous, 38 px de haut, à côté de la phrase d’accroche ([`SiteFooter.jsx`](../../dashboard/frontend/src/components/SiteFooter.jsx), `.site-footer-logo` dans `styles.css`).
- **Thèmes** : ivoire sur le thème sombre, nuit sur le thème clair ([`StatarenaLogo.jsx`](../../dashboard/frontend/src/components/StatarenaLogo.jsx)).
- **Icône de l’onglet** : elle suit le thème du site (`icon-dark.svg` ou `icon-light.svg`), et la page n’en nomme qu’une : le script de thème de [`app/(locale)/loc/[lang]/layout.jsx`](../../dashboard/frontend/app/%28locale%29/loc/%5Blang%5D/layout.jsx), la mise en page de chaque langue, écrit lui-même ce lien, qui ne figure donc pas dans `metadata.icons`. Sans scripts, la page nomme `favicon.svg`, qui suit les couleurs du système. `faviconVersion`, dans le même fichier, augmente à chaque nouveau dessin.
- **Couleur du navigateur** (`theme-color`) : le fond de la page dans le thème du site (`#0E0F12` sombre, `#F6F8FB` clair). Le même script écrit cette balise, seule de son espèce dans la page, et `viewport` ne la nomme donc pas. Sans scripts, la page reste sombre et nomme `#0E0F12`.
- **Icônes d’application** : `/api/vega-image?kind=icon&size=180|192|512`, dessinées par le serveur.
- **Image de partage** : le mot sur une image du film de présentation (plan Mixkit 42355, Stock Video Free License). L’ancienne adresse `/api/vega-image?kind=og` y renvoie. Les pages d’un joueur, d’un club ou d’un match ont la leur, dessinée par le serveur, avec « Vega* » en ivoire en haut à gauche (`/api/og`, [`og-cards.jsx`](../../dashboard/frontend/src/server/og-cards.jsx)).
- **Écran de chargement** : l’astérisque seul, qui tourne d’un pétale à la fois ([`PageLoader.jsx`](../../dashboard/frontend/src/components/PageLoader.jsx)). Les pages qui ont un squelette à leur forme (l’accueil, les compétitions, les matchs, les classements, les joueurs, la page d’un club ou d’une sélection) l’affichent à sa place ([`route-skeleton.js`](../../dashboard/frontend/src/services/route-skeleton.js)).
- **Images de rapport** : « Vega* » en haut à gauche de chaque carte ([`report-cards.jsx`](../../dashboard/frontend/src/server/report-cards.jsx)).

Contrôle de bout en bout : `node tests/e2e/brand.e2e.mjs <adresse du site> <dossier de preuves>`. Le 10 décembre 2026, sur le site public, deux de ses contrôles n’avaient pas suivi le site : B8 attend un logo de pied de page de 48 à 64 px de haut (38 px depuis le nouveau pied de page du 7 décembre), et B9 attend l’écran de chargement sur `/joueurs/`, qui s’ouvre maintenant sur son squelette.

## L’interface

Le logo ne change ni les couleurs ni la police de l’interface : elles vivent dans [`theme.css`](../../dashboard/frontend/src/theme.css), et le texte reste en Inter (auto-hébergée dans [`public/fonts`](../../dashboard/frontend/public/fonts/), licence OFL). Le bleu y est réservé à la sélection et aux signaux.

Des exceptions, où la voix de la marque est reprise telle quelle : les écrans du compte (`/connexion`, `/compte`, [`account.css`](../../dashboard/frontend/src/account.css)), la fenêtre d’accueil d’un nouveau compte ([`onboarding.css`](../../dashboard/frontend/src/onboarding.css)), les pages légales ([`legal.css`](../../dashboard/frontend/src/legal.css)) et le bandeau de mesure d’audience ([`consent.css`](../../dashboard/frontend/src/consent.css)).

- **Les titres de `/connexion`, de `/compte` et de la fenêtre d’accueil** sont en EB Garamond (auto-hébergée, `public/fonts/eb-garamond-*.woff2`, licence OFL), suivis d’un point rond (`.brand-dot`) repris du premier logo, « Vega. » : « Connexion. », « Mon compte. », « Bienvenue. ». Le monogramme du compte, dans son rond, est en EB Garamond, sans point : « L ».
- **Les titres des pages légales et du bandeau de mesure d’audience** sont en EB Garamond, suivis de l’astérisque du logo ([`BrandAsterisk.jsx`](../../dashboard/frontend/src/components/BrandAsterisk.jsx)) : « Mesure d’audience* ».
- **L’action principale** (« Se connecter ») : un bouton ivoire au texte nuit au thème sombre, nuit au texte ivoire au thème clair.
- **Le dessin** ([`AccountArt.jsx`](../../dashboard/frontend/src/components/AccountArt.jsx)) : des terrains d’entraînement de nuit vus du ciel, comme le plan du film derrière l’image de partage. Tracé en SVG, nuit et ivoire avec des halos verts sous les projecteurs, le même dans les deux thèmes, sans requête. Il remplit le panneau de nuit de `/connexion`, où « Vega* » avec « Sport » se pose en ivoire en bas à gauche, le haut des pages légales et celui de la première étape de la fenêtre d’accueil.

## Archives

Les kits STATARENA (le premier, puis le vert) restent pour mémoire dans ce dossier : guide et références (`guidelines`, `previews`, `source`, `tokens`, `web`, `manifest.json`). Leurs fichiers ont quitté le site le 29 novembre 2026 : `public/branding/` ne garde plus que `vega/`, et l’historique git les conserve.
