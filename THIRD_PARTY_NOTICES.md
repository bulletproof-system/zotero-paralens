# Third-party notices / 第三方许可声明

ParaLens is based on Zotero Plugin Template and is distributed under **AGPL-3.0-or-later**. Copyright: ltt and ParaLens contributors; upstream authors retain their rights. See [LICENSE](./LICENSE) for the full terms and warranty disclaimer.

| Component             | Distribution                                                                                                                                                   | License and source                                                                                                                                                |
| --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Zotero Plugin Toolkit | JavaScript bundled in the XPI; the version is recorded in `package-lock.json`.                                                                                 | [MIT license and copyright notice](./licenses/zotero-plugin-toolkit-LICENSE.txt) · [Upstream](https://github.com/windingwind/zotero-plugin-toolkit)               |
| BabelDOC 0.8.1        | Installed separately when the user chooses to install the Python backend. The XPI ships the ParaLens worker and adapter, not BabelDOC wheels, models or fonts. | [Upstream AGPL-3.0 declaration and license text](./licenses/BabelDOC-0.8.1-LICENSE.txt) · [Versioned source](https://github.com/funstory-ai/BabelDOC/tree/v0.8.1) |

PyMuPDF is a BabelDOC dependency also imported by the ParaLens adapter. Its [upstream licensing terms](https://pymupdf.readthedocs.io/en/latest/about.html) cover the AGPL and commercial options; ParaLens grants no commercial exception. `backend/uv.lock` records Python versions for source checkouts, not a license audit. Review transitive dependencies, native libraries, models and fonts separately before redistributing them. Zotero itself and the development tools are not bundled as part of the plugin.

The plugin settings display the notices offline and link to the source for the installed version. See [source distribution and build instructions](./docs/source-distribution.md).
