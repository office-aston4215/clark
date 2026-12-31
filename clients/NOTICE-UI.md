# Third-party sources in the UI

## Libraries in the chat's Markdown and formulas

`clients/ui/shared` (both the Windows app and the Android app). Licences read from each artifact's Maven Central POM
and the licence file it ships, 2026-12-21.

| Library | Version | Used in | Licence |
|---|---|---|---|
| commonmark-java `org.commonmark:commonmark`, `commonmark-ext-gfm-tables`, `commonmark-ext-gfm-strikethrough` (https://github.com/commonmark/commonmark-java) | 0.32.0 | both apps: Markdown parser | BSD-2-Clause |
| JLaTeXMath `org.scilab.forge:jlatexmath` (https://github.com/opencollab/jlatexmath) | 1.0.7 | Windows app: formulas | GPL-2.0-or-later with the classpath exception (`META-INF/LICENSE` in the jar) |
| JLaTeXMath-Android `ru.noties:jlatexmath-android` (https://github.com/noties/jlatexmath-android, archived) | 0.2.0 | Android app: formulas | GPL-2.0-or-later with the classpath exception (the repository's `LICENSE`, the same text as JLaTeXMath; the POM names only GPL-2) |

commonmark-java (`META-INF/LICENSE.txt` in the 0.32.0 jar):

```
Copyright (c) 2015, Atlassian Pty Ltd
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.

* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

JLaTeXMath: Copyright (C) 2009-2011 DENIZET Calixte; Copyright (C) Kris Coolsaet; Copyright (C) Nico Van Cleemput;
Copyright (C) Kurt Vermeulen; Copyright 2004-2007 Universiteit Gent. Licensed under the GNU General Public License,
version 2 or later, with this exception:

> As a special exception, the copyright holders of this library give you permission to link this library with
> independent modules to produce an executable, regardless of the license terms of these independent modules, and to
> copy and distribute the resulting executable under terms of your choice, provided that you also meet, for each
> linked independent module, the terms and conditions of the license of that module. An independent module is a
> module which is not derived from or based on this library.

Clark links both JLaTeXMath artifacts unmodified. Their source is at the URLs above. The fonts they bundle are under
the SIL OFL 1.1 (eufb10, eufm10, msam10, msbm10), the Knuth licence (cm*, wn*), public domain (stmary10, rsfs10), a
free licence (dsrom10) and GPL-2 (the fc* Greek fonts); the licence texts ship inside each artifact under
`org/scilab/forge/jlatexmath/fonts/licences`.

## The Browser page

`clients/ui/desktop` (the Windows app). Licence read from the artifact's Maven Central POM, 2026-12-26.

| Library | Version | Used in | Licence |
|---|---|---|---|
| Eclipse SWT `org.eclipse.platform:org.eclipse.swt.win32.win32.x86_64` (https://github.com/eclipse-platform/eclipse.platform.swt), unmodified; its jar holds Microsoft's `WebView2Loader.dll` | 3.136.0 | Windows app: HTML report windows | EPL-2.0 |

## The map a place is marked on

Map images from `tile.openstreetmap.org`, loaded while the map is open and not shipped with the apps: © OpenStreetMap
contributors, data under the ODbL, https://www.openstreetmap.org/copyright. The app changes their colours. Tile usage
policy: https://operations.osmfoundation.org/policies/tiles/ (read 2026-12-26).

The address search of the same window asks `nominatim.openstreetmap.org` from Core, only when the owner presses Search, at
most once a second and as `Clark`; its answers are under the same licence. Usage policy:
https://operations.osmfoundation.org/policies/nominatim/.

## Clark Sans (UI fonts, built from Inter and Pretendard)

`clients/ui/shared/src/commonMain/composeResources/font/clark_sans_{regular,medium,semibold}.ttf` and
`clark_display_semibold.ttf` are a Modified Version of Inter and Pretendard under the SIL Open Font License 1.1.
Each file holds Inter's glyphs first and Pretendard's for every character Inter lacks (Hangul and the rest), so one
font file per weight renders Latin and Korean on Compose Desktop (Skia has no per-glyph custom fallback) and Android.

| | Inter | Pretendard |
|---|---|---|
| URL | https://github.com/rsms/inter | https://github.com/orioncactus/pretendard |
| Version | 4.1, tag commit e3a3d4c57d5ecc01453a575621882a384c1995a3 | 1.3.9 (font version 1.309), tag commit 5c41199ea0024a9e0b2cb31735265056e5472d76 |
| Source | `InterVariable.ttf` (axes wght, opsz) from the release asset `Inter-4.1.zip` (SHA-256 9883fdd4a49d4fb66bd8177ba6625ef9a64aa45899767dde3d36aa425756b11e); the copy used, `D:\projects\clark-prototype\clients\android\app\src\main\res\font\inter_variable.ttf`, SHA-256 4989b125924991b90d05b2d16e0e388c48f7d5bb8b30539bbf9c755278d0ccaf | `Pretendard-Regular`, `-Medium`, `-SemiBold` `.ttf` from `public/static/alternative/` of the release asset `Pretendard-1.3.9.zip` (SHA-256 04be351a74d6bf7d60c480a3087e51d185485d35a52023142af1df19eb8c428a), as `composeResources/font/pretendard_*.ttf`: regular 6d0af5258997aec7354a6e340fc2325ba321c410ca48b3af858c8c3d6e92a324, medium 3bae579377eb8e9ac412cb4809ebc3de1d956ed75995c1e346f0c1311053f4e2, semibold 5e1c548732af70873103066c16e1369b9a8a871f0b38c321a1d5bc73e43cea2d |
| Licence | SIL OFL 1.1, from the release's `LICENSE.txt` | SIL OFL 1.1, from the repository's `LICENSE` |

Build: `uv run --no-project --with fonttools python scripts/build_ui_fonts.py` (fontTools 4.69.1, 2026-12-21).

- Inter is instanced to static TrueType: text at opsz 14 and wght 400, 500, 600; display at opsz 32, wght 600.
- Pretendard Regular, Medium and SemiBold are paired with wght 400, 500 and 600 (display with SemiBold),
  scaled to Inter's units per em (both are 2048, so unchanged), and cut to the characters Inter does not map, keeping
  all their layout features. Their `vhea` and `vmtx` tables (vertical metrics) are dropped, as Inter has none.
- The two are merged with fontTools' Merger, Inter first. Inter's hinting, layout features (kern, tnum and the rest),
  `hhea` and `OS/2` vertical metrics and licence name records are kept; Pretendard's hinting is dropped by the merger.
- Reserved Font Names: the family is renamed "Clark Sans" (text) and "Clark Sans Display" (display), with subfamilies
  Regular, Medium and SemiBold. The copyright record names both projects.

| File | Bytes | SHA-256 |
|---|---|---|
| clark_sans_regular.ttf | 2,812,464 | 250bbf0323b4c0e817724f5aba6e4aa49fa6549a5fc9fc34fc0e941264dbdcb9 |
| clark_sans_medium.ttf | 2,788,644 | c72a8544ab1c7e4ec04cd03617fbcf9ee8786c4db9e1361c16f269d7697bf28c |
| clark_sans_semibold.ttf | 2,759,644 | 12c9ee3b03425951beaa1d7f1f8cf8f40bd44347b7cdceb5d316245b5a5d5326 |
| clark_display_semibold.ttf | 2,758,272 | 3763cdfe4ef6d126072c7ef5bd5d36a12717df9b552a6044337a875c5d898484 |

Inter: Copyright (c) 2016 The Inter Project Authors (https://github.com/rsms/inter),
with Reserved Font Name 'Inter'.

Pretendard: Copyright (c) 2021, Kil Hyung-jin (https://github.com/orioncactus/pretendard),
with Reserved Font Name 'Pretendard'.

Copyright 2014-2021 Adobe (http://www.adobe.com/),
with Reserved Font Name 'Source'.
Source is a trademark of Adobe in the United States and/or other countries.

Copyright 2021 The M+ FONTS Project Authors (https://github.com/coz-m/MPLUS_FONTS),
with Reserved Font Name 'M PLUS 1'.

```
-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION AND CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```
