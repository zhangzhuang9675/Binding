THIRD PARTY NOTICES
====================

cloud-auto-save v0.8.18
------------------------
The complete upstream source is included under `vendor/cloud-auto-save/`.
It is licensed under GNU Affero General Public License v3.0 (AGPL-3.0).
See `vendor/cloud-auto-save/LICENSE` and its upstream notices/readme.

Source archive SHA-256:
961676452dc4383ebc9b5db269e15ef4c13ea2b16d4eda2a96a4bdb750a7c49e

Upstream source: https://github.com/OzoO0/cloud-auto-save/tree/v0.8.18

CloudSaver public source (MIT)
-----------------------------
Binding's Telegram public-channel discovery adapter was developed with reference
to the public DOM selectors, message extraction and `before` cursor strategy in
CloudSaver's `backend/src/services/Searcher.ts`. The optional service client also
implements its public login/search protocol. Binding uses its own Python
transport, source validation, persistence and frontend.

Reference revision: 672cc48ab656973de2675383c966a5336d9de372
Upstream source: https://github.com/jiangrui1994/CloudSaver/tree/672cc48ab656973de2675383c966a5336d9de372
Copyright (c) 2024 CloudSaver
The complete MIT permission notice is retained in `vendor/licenses/CloudSaver-MIT.txt`.

cloud-auto-save-x resource search (AGPL-3.0)
------------------------------------------
The optional CloudSaver, PanSou and net resource-search service protocols were
also reviewed against cloud-auto-save-x's public `resource_search.py` at revision
8153be98b59f5597b8bc6ea7c86c4fedaf598636. No third-party service address is bundled
as a default and no upstream deployment is required by Binding.

Upstream source: https://github.com/OzoO0/cloud-auto-save-x/tree/8153be98b59f5597b8bc6ea7c86c4fedaf598636
License: GNU Affero General Public License v3.0.
Binding is distributed under AGPL-3.0; see `LICENSE`.


Automatic film selection metadata references
-------------------------------------------
Binding's optional daily-selection workflow also references CloudSaver's
`backend/src/services/DoubanService.ts` public hot-list protocol and CAS-x's
`backend/app/thirdparty/douban_client.py` recent-hot metadata protocol at the
revisions recorded above. The clients and persistence logic are implemented
in Python for Binding; no upstream Cookie constants or mock-film fallbacks
are included. The CloudSaver MIT notice above applies to that reference too.
Daily selection, Binding catalog checks and candidate review are Binding's
own workflow, not a claim that either upstream provides this full automation.
