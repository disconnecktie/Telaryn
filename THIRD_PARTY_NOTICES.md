# Third-party dependency and asset notices (release candidate)

Telaryn is proprietary first-party software. Its [LICENSE](LICENSE) covers only the
rights the Telaryn owner can grant. **This file does not replace upstream license
texts or grant any new license to third-party content.**

## JavaScript dependency inventory

The checked-in `frontend/package-lock.json` identifies 246 non-root npm package
records, including transitive dependencies and platform-specific optional binaries.
Its declared license distribution at the time of review is:

| License in npm lockfile | Package records |
| --- | ---: |
| MIT | 191 |
| Apache-2.0 | 17 |
| ISC | 12 |
| MPL-2.0 | 12 |
| BSD-2-Clause | 8 |
| BSD-3-Clause | 3 |
| MIT-0 | 1 |
| CC-BY-4.0 | 1 |
| BlueOak-1.0.0 | 1 |

The less common licenses in the lockfile include:

- **CC-BY-4.0:** `caniuse-lite` (browser-compatibility dataset derived from [Can I Use](https://caniuse.com/)). **Attribution:** Browser compatibility data from [caniuse.com](https://caniuse.com/), licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The upstream project [requests attribution to caniuse.com](https://github.com/browserslist/caniuse-lite#license).
- **MPL-2.0:** `lightningcss` and related native platform packages
- **BlueOak-1.0.0:** `minimatch`
- **MIT-0:** `@csstools/color-helpers`

No installed npm package directories or compiled frontend bundles are tracked in this
release-candidate Git tree. A future distributed frontend bundle or container image
must separately preserve upstream notices and other obligations.

The list above summarizes *declared package metadata*, not independently verified
licenses of all package files and transitive subcomponents. Installation of dependencies
via `npm ci` remains subject to each package's own terms. Review exact package
versions, upstream notices, and whether any dependency code or data is included in
distributed bundles before shipping a packaged client or modified third-party library.

## Python dependencies

`requirements.txt` and `requirements-dev.txt` include FastAPI, SQLAlchemy,
Alembic, Azure SDK components, OpenAI's Python SDK, ReportLab, Pillow and other
third-party libraries. A CI metadata audit inspected **62 exactly pinned Python
runtime packages** and verified installed versions. All 62 reported a license
name or expression, including **one LGPLv3** classification and **two MPL-related**
classifications:
- `psycopg[binary]==3.2.10`: LGPLv3 per installed metadata; [upstream license](https://github.com/psycopg/psycopg/blob/master/LICENSE.txt).
- `certifi==2026.7.22`: MPL-2.0 per installed metadata; [upstream license](https://github.com/certifi/python-certifi/blob/master/LICENSE).
- `tqdm==4.70.0`: MPL-2.0 AND MIT per installed metadata; [upstream license and attribution](https://tqdm.github.io/licence/).

### Authlib protocol validation addition (14 December 2026)

The development MCP OAuth adapter now imports `Authlib==1.9.11`
from the runtime requirements. Upstream release metadata and source
declare BSD-3-Clause; see the [pinned release](https://pypi.org/project/Authlib/1.9.11/)
and [upstream source](https://github.com/authlib/authlib/tree/9e8ec0f504b02c5f27f599f83da5438409176369).
The earlier 62-package inventory is historical, not the current
dependency count. Authlib depends on cryptography and joserfc;
inventory resolved transitive versions and preserve upstream notices
before distribution. This is a metadata/source review, not a
vulnerability audit or redistribution approval.

### Upstream license-text and distribution-scope review (10 November 2026)

An initial upstream-source check supports the three license classifications above:

- **Psycopg 3.2.10:** PyPI declares LGPLv3 for the pinned `psycopg` release.
  The `[binary]` extra installs a separately packaged, self-contained
  `psycopg-binary` implementation, including compiled components and bundled
  native libraries. [Psycopg installation and bundled-binary explanation](https://www.psycopg.org/psycopg3/docs/basic/install.html)
  and [pinned PyPI release](https://pypi.org/project/psycopg/3.2.10/).
  **Before distributing a production Docker image or binary package**, inventory
  the actual installed wheel and native libraries and fulfill all applicable
  notices and LGPL requirements; the source repository does not contain the wheel.
- **Certifi:** PyPI confirms MPL-2.0, and the [upstream LICENSE](https://github.com/certifi/python-certifi/blob/master/LICENSE)
  describes the Mozilla-derived certificate authority bundle. Retain upstream
  notices when redistributing that bundled data in a packaged application.
- **tqdm:** The [upstream license text](https://tqdm.github.io/licence/)
  identifies MPL-2.0 for principally maintained files and MIT terms for specified
  contributions. Its project-level combined metadata does **not** imply every
  file can be relicensed as MIT.

This is a **source-level license classification and notice-scope check**, not
independent verification of every package byte, legal advice, or distribution
approval. No installed dependency wheels, `node_modules/`, Docker images,
or built frontend bundles are committed to this source candidate. Build-time
and runtime distributions have separate third-party obligations.

## Artwork, icons and marks

- `frontend/public/telaryn-mark.svg` and Telaryn product artwork are presented
  under the first-party proprietary notice **only to the extent they are original
  works owned by Telaryn's copyright owner**.
- Eight unused assets were excluded from the current release tree after
  an automated reference audit. Their exact historical paths are
  `frontend/public/atlas-icon.png`,
  `frontend/public/atlas-icon-180.png`,
  `frontend/public/atlas-icon-192.png`,
  `frontend/public/atlas-icon-512.png`,
  `frontend/public/favicon.svg`,
  `frontend/src/assets/react.svg`,
  `frontend/src/assets/vite.svg`, and
  `frontend/public/icons.svg`.
  Their deletion commits were examined on 10 November 2026; the content remains
  accessible through older commits of the same repository. **A source-available
  release exposing these commits requires rights/provenance review of the
  historical files too**, or a separately approved history strategy.
  Deleting a path from the current tree is not enough. The
  [official Vite create-vite license](https://github.com/vitejs/vite/blob/main/packages/create-vite/LICENSE)
  makes Vite-generated starter template files CC0, but this does not transfer
  React, Vite or other brand/trademark rights or establish that every
  historical SVG was sourced from that exact release.
- Historical `frontend/public/icons.svg` contained identifiable Bluesky,
  Discord, GitHub, and X social-platform symbol artwork alongside generic icons.
  The owner explicitly confirmed on 10 November 2026 that these symbols were
  **not assets they supplied**. The same confirmation applies to the React/Vite
  starter logos in the historical commits. These are third-party or inherited
  template assets, **not first-party Telaryn/Atlas image creations**, and the
  proprietary license makes no ownership claim over them. The sprite has
  been removed from the current tree after a no-reference guard was added;
  it and the React/Vite starter icons remain available in prior Git commits.
  The social glyphs are subject to their respective brand guidelines and
  potentially copyright terms. For example,
  [Bluesky's social-icon guidance](https://bsky.social/about/support/branding)
  permits specified social profile linking, while
  [GitHub's brand toolkit](https://brand.github.com/foundations/logo)
  defines authorized uses of its logos. Neither gives Telaryn exclusive ownership
  of those marks. Confirm the actual SVGs' origin/redistribution rights or
  replace them if reused; assess the historical starter-logo contents separately.
  No active public frontend reference to the sprite was found in targeted
  manual inspection; CI checks source references across all frontend text
  files before accepting its absence.
### Historical third-party icon policy review (10 November 2026)

An additional inspection of retained historical SVG content identified the
exact glyph types and confirmed that they remain **absent from the current
release tree**, but exposed in Git commits if the repository becomes public:

| Former path | Historical content | Upstream use-rights context |
| --- | --- | --- |
| `frontend/public/favicon.svg` | Vite-style graphical mark | May be from a create-vite template; precise upstream file/version not independently matched |
| `frontend/src/assets/vite.svg` | Vite graphical mark | Vite [create-vite template files are CC0](https://github.com/vitejs/vite/blob/main/packages/create-vite/LICENSE), if the copied file originated in that template; trademark rights are separate |
| `frontend/src/assets/react.svg` | React atom-style logo, class `iconify--logos` | Mark is not the creator's proprietary artwork; original icon distributor/license and trademark permissions have not been independently established |
| `frontend/public/icons.svg` | Bluesky butterfly, Discord, GitHub Invertocat, X emblem, plus generic social/documentation glyphs | Historical SVG sprite has no confirmed attribution chain; [Bluesky](https://bsky.social/about/support/branding), [Discord](https://discord.com/branding), [GitHub](https://brand.github.com/foundations/logo) and [X](https://about.x.com/en/who-we-are/brand-toolkit) each impose independent brand-use limits |

**Rights distinction:** Vite's license grants CC0 to files copied from its
`template-*` directories; the create-vite package itself is MIT. Neither
license releases other organizations' trademarks, guarantees the exact historical
SVG came from that distribution, or grants unrestricted use of modified
platform logos. The old social glyphs do not appear to have been active UI
dependencies, and the current release source has removed them. This inspection
does **not** claim blanket legal clearance for publishing their *retained Git
history*.

Before source publication, the owner must explicitly choose between:
(a) making the existing repository's historical SVGs visible while preserving
the third-party carve-outs and accepting the remaining provenance/rights
questions, subject to appropriate legal review; or (b) preparing a separate
clean-history source candidate (or another specifically approved content
remediation) that does not carry the old third-party icons. **No history rewrite,
repository replacement, publication or deployment is authorized by this note.**

- **Owner-provided provenance statement (9 November 2026):** The Telaryn
  owner confirmed they personally generated all four PNG assets remaining in
  the current source tree: `frontend/public/telaryn-apple-touch-icon.png`,
  `frontend/public/telaryn-icon-192.png`,
  `frontend/public/telaryn-icon-512.png`, and
  `frontend/src/assets/hero.png`. No outside asset-source attribution was
  identified by the owner. This records provenance as reported, not
  independently verified exclusive copyright ownership or the generation
  platform's commercial/distribution terms. AI-generated elements may have
  limited copyright protection depending on jurisdiction and human authorship.
- **Owner-provided historical Atlas provenance statement (10 November 2026):**
  Owner reported creating the Atlas and Telaryn branding using ChatGPT, in
  response to a question covering four historical Atlas PNGs and an old
  favicon. The four `atlas-icon*.png` files are owner-attested first-party
  creations. Subsequent source inspection found the separately tracked
  `frontend/public/favicon.svg` is a **Vite-branded graphic**; its origin
  cannot responsibly be treated as independently verified first-party
  ChatGPT output merely from the broader answer. Classify that SVG with the
  framework/template marks pending source attribution. All five old files
  remain accessible in Git history; neither the historical React/Vite logos
  nor social-network glyphs are claimed as owner-created.

## ChatGPT image-generation provenance and rights review (10 November 2026)

The owner confirmed that **ChatGPT** was the generation tool for their Atlas
and Telaryn artwork, covering four active Telaryn PNGs and four historical
Atlas icon PNGs. The old `favicon.svg` is Vite-branded and its own provenance
needs separate treatment, as discussed above. This supplements the
owner-provided statements; no prompts, accounts or private conversations are
included in the public candidate.

The [OpenAI Terms of Use](https://openai.com/policies/terms-of-use/) effective
January 1, 2026 state that, as between the user and OpenAI, the user owns Output
to the extent permitted by applicable law, and OpenAI assigns any rights it may
have in that Output. The [OpenAI ChatGPT help article](https://help.openai.com/en/articles/6783457-what-is-chatgpt)
also confirms commercial reuse of generated output, subject to the Terms and
applicable policies. Output may not be unique; these terms do not grant
third-party intellectual-property or trademark rights.

**Platform permission is not a finding of exclusive copyright.** Under the
[U.S. Copyright Office's January 2025 guidance](https://www.copyright.gov/newsnet/2025/1060.html),
copyright protection for AI-assisted images depends on sufficient human-authored
expression; prompts alone may be insufficient. The degree of human editing and
authorship for these particular image files has not been independently examined.
Telaryn's proprietary notice therefore reserves rights only in legally
protectable first-party expression, and it does not claim rights in third-party
logos. No independent image-similarity or third-party-rights clearance has
been performed.

## Retained SVG historical inspection — 10 November 2026

The existing Telaryn Git history is intentionally retained at the owner's direction.
For the four former SVG paths below, GitHub commit-path history was retrieved from
`release/source-candidate`, and each historical file's SVG text was examined
at its original source-staging commit. The current release tree (434 Git tree
entries at `2667306e777d`) contains none of these four paths.

| Retained historical file | Source-staging commit | Inspection result and disposition |
| --- | --- | --- |
| `frontend/public/favicon.svg` | `4ed887bad53c` | Stylized Vite mark; no confirmed precise source version or independent trademark grant; historical only |
| `frontend/src/assets/react.svg` | `e96f3e19eef7` | React atom mark with `iconify--logos` class; Iconify framework MIT license does **not** establish the license for a particular logo; historical only |
| `frontend/src/assets/vite.svg` | `e96f3e19eef7` | Vite-branded SVG; create-vite template files are CC0 if that is the actual source, but exact provenance and trademark rights remain unverified; historical only |
| `frontend/public/icons.svg` | `4ed887bad53c` | SVG sprite includes branded Bluesky, Discord, GitHub and X symbols plus generic icons; historical only; specific upstream artwork sources not established |

Relevant upstream references:
- [Vite create-vite LICENSE](https://github.com/vitejs/vite/blob/main/packages/create-vite/LICENSE): MIT for create-vite; CC0 for files in or generated from `template-*` directories.
- [Iconify icon-set licenses](https://icon-sets.iconify.design/) and [Iconify license scope](https://github.com/iconify/iconify): icon data can have different terms from the MIT framework.
- Brand usage guidance links appear in the historical asset table above.

**Review disposition:** The owner selected keeping the existing repository history
rather than doing a clean-history release. This resolves the *history strategy*
question, not the historical-content authorization question. None of the four
files appears in the current tree; old commits still expose them if the repository
is made public. Existing evidence supports documenting these as third-party
historical artifacts, not asserting exclusive rights to them. Exact-source
attribution, any required notices, legal/trademark permissions, and review of
other historical disclosures remain open. Do not treat this note as permission to
publish, modify repository visibility, or ship compiled distributions.

## Verified original Vite template provenance (10 November 2026)

A direct **byte-for-byte UTF-8 content comparison** through GitHub's file
contents API matched all four historical Telaryn SVGs at their original
source-staging commits to the current official Vite `create-vite/template-react`
source files. Both compared contents and lengths were identical:

| Historical Telaryn path | Vite template source at `vitejs/vite` |
| --- | --- |
| `frontend/public/favicon.svg` | [`packages/create-vite/template-react/public/favicon.svg`](https://github.com/vitejs/vite/blob/main/packages/create-vite/template-react/public/favicon.svg) |
| `frontend/src/assets/react.svg` | [`packages/create-vite/template-react/src/assets/react.svg`](https://github.com/vitejs/vite/blob/main/packages/create-vite/template-react/src/assets/react.svg) |
| `frontend/src/assets/vite.svg` | [`packages/create-vite/template-react/src/assets/vite.svg`](https://github.com/vitejs/vite/blob/main/packages/create-vite/template-react/src/assets/vite.svg) |
| `frontend/public/icons.svg` | [`packages/create-vite/template-react/public/icons.svg`](https://github.com/vitejs/vite/blob/main/packages/create-vite/template-react/public/icons.svg) |

The [official create-vite LICENSE](https://github.com/vitejs/vite/blob/main/packages/create-vite/LICENSE)
applies CC0 1.0 Universal to files under `template-*` directories and
files generated from them. This **resolves the provenance and copyright-license
classification of these exact four template copies**; earlier sections describing
their template provenance as unverified reflect earlier inspection stages, not
the latest result. The React SVG also matches the Vite template rather than
requiring an inferred independent Iconify redistribution chain.

**Separate rights remain:** CC0 for starter-template file content does not
grant exclusive ownership or waive brands' trademark restrictions or imply
endorsement. The embedded React, Vite, Bluesky, Discord, GitHub and X marks
must be characterized as third-party marks. No attempt is made to relicense
them as Telaryn-owned artwork. Historical files remain accessible in retained
Git commits if the repository is published, although they are absent from the
current source tree. This matching is limited to these four SVGs, not the
full-history security/privacy review, other dependencies, or built artifacts.

## Final source-publication rights assessment (10 November 2026)

**Scope:** Proposed publication of the existing Telaryn source Git repository,
with retained Git history, under its first-party proprietary LICENSE.
**Excluded from this source-publication assessment:** distribution of built Docker
images, native wheels, installed Python/npm packages, hosted-service deployment,
or permission to use third-party marks as Telaryn branding.

| Component | Verified evidence | Source-publication disposition |
| --- | --- | --- |
| JS dependencies | 246 non-root package lockfile records inventoried by declared license (MIT, Apache-2.0, ISC, MPL-2.0, BSD-2/3, MIT-0, CC-BY-4.0, BlueOak-1.0.0). No installed npm packages or build bundles tracked | Metadata-based source-reference review complete; retain attribution to Can I Use, link upstream terms; package-byte and compiled-bundle redistribution audits remain separate |
| Python dependencies | CI metadata inventory for 62 pinned runtime packages; official license texts independently checked for `psycopg[binary]` (LGPLv3), `certifi` (MPL-2.0), and `tqdm` (file-specific MPL-2.0/MIT) | No vendored wheels or libraries in tracked source; no identified condition that automatically relicenses the original first-party source. A shipped image/wheel requires its own native-library inventory and compliance package |
| Historical starter SVGs | Four files byte-identical to official `vitejs/vite/packages/create-vite/template-react/` equivalents; create-vite LICENSE places files in `template-*` directories under CC0 | Origin and stated template-file copyright license substantiated. These historical files are not claimed as exclusive Telaryn assets. Third-party trademark and endorsement restrictions remain separate |
| Current and prior AI-generated PNG artwork | Owner attests generation through ChatGPT; OpenAI consumer Terms effective 1 January 2026 assign output rights as between user/OpenAI to extent permitted by law | Use rights supported; exclusive copyrightability, similarity to third-party works and trademark clearance are not independently established. LICENSE claims only protectable owned expression |
| Third-party brands and marks | Historical template contains React, Vite and social-network symbols; no current-tree use for the four historical SVG files | No general trademark license claimed; keep third-party identification factual, avoid suggesting sponsorship/endorsement; legal assessment needed before use as promotional branding |
| Telaryn proprietary notice | First-party rights expressly reserved, third-party licensed materials excluded, hosted-service terms separated | No apparent conflict found at source-reference level; proprietary terms cannot override licenses applicable to third-party material |

**Official upstream sources checked:**
- [Vite create-vite license and template CC0 scope](https://github.com/vitejs/vite/blob/main/packages/create-vite/LICENSE)
- [Psycopg LGPLv3 text](https://github.com/psycopg/psycopg/blob/master/LICENSE.txt), and [binary installation guidance](https://www.psycopg.org/psycopg3/docs/basic/install.html)
- [Certifi Mozilla-derived CA bundle license](https://github.com/certifi/python-certifi/blob/master/LICENSE)
- [tqdm per-file licenses](https://github.com/tqdm/tqdm/blob/master/LICENCE)
- [Can I Use / caniuse-lite license and attribution](https://github.com/browserslist/caniuse-lite#license)
- [OpenAI consumer Terms of Use effective 1 January 2026](https://openai.com/policies/terms-of-use/)
- [US Copyright Office AI copyrightability guidance](https://www.copyright.gov/newsnet/2025/1060.html)

**Technical rights-review conclusion:** No newly identified third-party license
conflict blocks publishing the reviewed source *on the evidence examined*,
provided existing third-party exceptions and attribution are retained. This
conclusion is limited to upstream metadata, direct inspected files and listed
license texts. It does **not** certify every dependency or historical byte,
grant trademark permissions, establish exclusive copyright in AI output, or
serve as legal counsel's opinion. The existing historical asset analysis above
contains earlier provisional observations superseded by later exact-match
verification.

**Open before public visibility:** Owner's final sign-off on the exact source
tree and retained history; unresolved disclosure/privacy concerns (if any);
evaluation of legal/trademark risk as warranted. Independently inventory
installed dependencies, bundled native libraries, actual frontend distribution
contents, notices and license texts **before shipping built binaries or images**.
Changing visibility, merging the PR or deploying to production still requires
separate authorization.

## Release handling

Before making this repository public, the owner should confirm the included
dependencies and assets may be distributed in source form, attach or retain
required copyright notices where relevant, and confirm the hosted application's
Privacy and Terms policies accurately describe its current behavior.

**Status: JS/Python package metadata inventories complete; upstream license
classifications for the three flagged Python packages checked against current
official documentation; unused starter/legacy assets removed only from the
current tree. Owner-attested provenance recorded for four current PNGs
and four historical Atlas icon PNGs. The old Vite-branded favicon is
considered separately as a template/brand-mark asset.
OpenAI ChatGPT output-use terms reviewed and generator identified; exclusive
copyright, historical third-party glyph/starter-logo rights, built-distribution
notices, retained-history content, and final owner/legal approval remain
pending.**
