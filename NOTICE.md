# Notices

Required Notice: Copyright 2027 Aston4215

Clark 1.0.0, published 2027-01-01. Clark is licensed under the PolyForm Noncommercial License 1.0.0: the terms are in
[LICENSE.md](LICENSE.md) and at <https://polyformproject.org/licenses/noncommercial/1.0.0>. Whoever passes on Clark or a
part of it passes on those terms (or that address) and the `Required Notice:` line above.

## What the license does not cover

The license covers the code, documents and artwork that Aston4215 wrote for Clark. It does not cover, and grants no
rights in, what belongs to others. That stays under its own terms, listed below.

### In this repository

| What | Where | Terms |
|---|---|---|
| Clark Sans fonts, built from Inter and Pretendard | `clients/ui/shared/src/commonMain/composeResources/font/` | SIL OFL 1.1; text and copyrights in [clients/NOTICE-UI.md](clients/NOTICE-UI.md) |
| Gradle wrapper | `clients/android/gradlew`, `gradlew.bat`, `gradle/wrapper/` | Apache-2.0 |
| Logos of Dooray, GitHub, Google, KakaoTalk, Notion and Slack | `clients/ui/shared/src/commonMain/composeResources/drawable/logo_*.png` | Trademarks of their owners, used only to name the service a connection goes to. No endorsement is implied |

### Libraries the apps contain or install

The texts of Apache-2.0, EPL-2.0, GPL-2.0 and MIT are in [licenses](licenses). The Windows app holds these files in
`app/resources/clark`, the Android apps in their assets, under `legal`.

[clients/NOTICE-UI.md](clients/NOTICE-UI.md) has the details of the libraries for Markdown, formulas and the Browser
page, and of the map.

| Library | Used in | Terms |
|---|---|---|
| Azure Speech SDK (`azure-cognitiveservices-speech`, `com.microsoft.cognitiveservices.speech:client-sdk`) | Windows, Android | Proprietary: Microsoft Software License Terms, <https://aka.ms/csspeech/license> |
| Google Play services (`play-services-location`, `play-services-wearable`) | Android | Proprietary: Android Software Development Kit License, <https://developer.android.com/studio/terms> |
| JLaTeXMath, JLaTeXMath-Android | Windows, Android | GPL-2.0-or-later with the classpath exception |
| Eclipse SWT, with Microsoft's `WebView2Loader.dll` | Windows | EPL-2.0; the loader under its own license, in the SWT jar's `about_files` |
| commonmark-java | Windows, Android | BSD-2-Clause |
| Firebase Messaging, AndroidX, Compose Multiplatform, Kotlin libraries, OkHttp | Android; the last three also Windows | Apache-2.0 |
| JNA | Windows | Apache-2.0 or LGPL-2.1-or-later; Clark uses it under Apache-2.0 |
| ONNX Runtime | Windows, Android | MIT |
| Java runtime | the Windows installer | The license of the JDK it was packaged with, in the runtime's `legal` folder |
| uv | the Windows installer | Apache-2.0 or MIT |
| Python packages | Windows | Each package's own license, in its `.dist-info` folder. `uv.lock` lists them all |

### Models and programs that setup downloads

They are not in this repository.

| What | Terms |
|---|---|
| Supertonic 3 (speech) | OpenRAIL-M. **It restricts what the model may be used for**, and whoever passes the model on must pass on those restrictions: <https://huggingface.co/Supertone/supertonic-3> |
| Whisper large-v3-turbo, OpenVINO int8 (speech recognition) | MIT |
| Smart Turn v3.2 (end of a turn) | BSD-2-Clause |
| Silero VAD v6.3 (speech detection; the Android apps contain it) | MIT, Copyright (c) 2020-present Silero Team |
| BAAI bge-m3 (memory search) | MIT |
| BAAI bge-reranker-v2-m3 (memory search) | Apache-2.0 |
| llama.cpp (local language models) | MIT |

A language model that the owner adds has its own license.
