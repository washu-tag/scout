# Changelog

## [6.3.0](https://github.com/washu-tag/scout/compare/v6.2.0...v6.3.0) (2026-12-30)


### Features

* **charts:** extra volumes for report-viewer and the Open WebUI bootstrap Job ([#1258](https://github.com/washu-tag/scout/issues/1258)) ([8ec826e](https://github.com/washu-tag/scout/commit/8ec826ed0f2f1bc997f99a71572149fdf56e4324))
* **deploy:** ship JupyterHub, the report viewer and monitoring in the GitOps package ([#1246](https://github.com/washu-tag/scout/issues/1246)) ([59aafeb](https://github.com/washu-tag/scout/commit/59aafeb0147d5e77fc98d15973ee80816919369d))
* **valkey:** Valkey endpoint vars ([#1254](https://github.com/washu-tag/scout/issues/1254)) ([0db6012](https://github.com/washu-tag/scout/commit/0db601276a35715c243a2ca7c767d920e52b8371))


### Bug Fixes

* **ansible:** pass the Helm timeout as `timeout` so kubernetes.core 7.0.0 installs work ([#1179](https://github.com/washu-tag/scout/issues/1179)) ([5a41a97](https://github.com/washu-tag/scout/commit/5a41a9730b5457b93666042ef60fba181821b542))
* **aws:** let the launchpad frame the Temporal UI ([#1242](https://github.com/washu-tag/scout/issues/1242)) ([138a7b2](https://github.com/washu-tag/scout/commit/138a7b299828e905d14333d724ed137c61671093))
* **deps:** clear the hl7-transformer and hl7-listener scan findings ([#1286](https://github.com/washu-tag/scout/issues/1286)) ([f426087](https://github.com/washu-tag/scout/commit/f4260879eaef9376b9405759b72b5255054aee0f))
* **hive-metastore:** accept CVE-2026-12860 in Hadoop's bundled bcprov ([#1275](https://github.com/washu-tag/scout/issues/1275)) ([ff36237](https://github.com/washu-tag/scout/commit/ff362373c3515aa5009fba04d18747f85e6a07df))
* **hive-metastore:** accept CVE-2026-12860 in Hadoop's bundled bcprov until a new apache/hive tag ([ff36237](https://github.com/washu-tag/scout/commit/ff362373c3515aa5009fba04d18747f85e6a07df))
* **hive-metastore:** accept CVE-2026-59282 and CVE-2026-93452 in apache/hive's bundled jars ([#1285](https://github.com/washu-tag/scout/issues/1285)) ([efac5f0](https://github.com/washu-tag/scout/commit/efac5f06e434853b0b8ca3a47e47010a7d075bd3))
* **superset:** serve Superset's own nonce CSP instead of the global policy ([#1252](https://github.com/washu-tag/scout/issues/1252)) ([05b9bbc](https://github.com/washu-tag/scout/commit/05b9bbcb29af589485690be6c03d0cb70c4f6214))

## [6.2.0](https://github.com/washu-tag/scout/compare/v6.1.0...v6.2.0) (2026-12-23)


### Features

* **data-explorer:** share Data Explorer's stylesheet with Pluggable Apps as a package ([#1240](https://github.com/washu-tag/scout/issues/1240)) ([081d35a](https://github.com/washu-tag/scout/commit/081d35a2a4109dcfb1df2adef5d08e62151322d5))
* **data-explorer:** tell people about worklists in the launchpad bell, and warn when they may not open its sessions ([#1239](https://github.com/washu-tag/scout/issues/1239)) ([4fc5eaa](https://github.com/washu-tag/scout/commit/4fc5eaac9d92e64b96a753cfad3368398db6bea4))
* **open-webui:** upgrade Open WebUI to 0.14.3 ([#1249](https://github.com/washu-tag/scout/issues/1249)) ([a97267a](https://github.com/washu-tag/scout/commit/a97267a98d5dd31ab9f711576619416bdba290b6))
* **report-viewer:** show the viewer while a search loads, with one shared load ([#1244](https://github.com/washu-tag/scout/issues/1244)) ([d4ba11f](https://github.com/washu-tag/scout/commit/d4ba11f3795b68aee9af23ffad64a4d3327d547f))
* **xnat:** size the XNAT container from inventory with xnat_resources ([#1234](https://github.com/washu-tag/scout/issues/1234)) ([4d0ca41](https://github.com/washu-tag/scout/commit/4d0ca419bfa4780d45fa29a921d8c97f8c90d76d))


### Bug Fixes

* **ci:** retry release steps that read GHCR and GitHub right after writing ([#1243](https://github.com/washu-tag/scout/issues/1243)) ([10ecf15](https://github.com/washu-tag/scout/commit/10ecf157467762e55c38c3accf3002722c6917bb))
* **data-explorer:** one subject timeline, read-only quality on a session's page, and no password-manager fill in people search ([#1238](https://github.com/washu-tag/scout/issues/1238)) ([25eda2a](https://github.com/washu-tag/scout/commit/25eda2a001df260464a782c19faf61031860d9d4))
* **security:** update Keycloak to 26.8.4 and the HL7 listener's Tomcat to 11.0.30 ([#1255](https://github.com/washu-tag/scout/issues/1255)) ([5be558a](https://github.com/washu-tag/scout/commit/5be558a7d0641ab531cef8a3d3d69d4b55985110))

## [6.1.0](https://github.com/washu-tag/scout/compare/v6.0.0...v6.1.0) (2026-12-21)


### Features

* **chat:** ask for a date range before searching every year ([#1221](https://github.com/washu-tag/scout/issues/1221)) ([fb9e4d4](https://github.com/washu-tag/scout/commit/fb9e4d4b88e1e92609da0be97a5ae19228de577c))
* **chat:** give the report viewer more room in chat ([#1220](https://github.com/washu-tag/scout/issues/1220)) ([ab61163](https://github.com/washu-tag/scout/commit/ab61163cfd1c21e968022c963ff48c14a8805aad))
* **report-viewer:** show real search progress and speed up large loads ([#1241](https://github.com/washu-tag/scout/issues/1241)) ([6704803](https://github.com/washu-tag/scout/commit/6704803fe49b2cb0cd59bf2007f881d5861ccf0c))


### Bug Fixes

* **data-explorer:** keep a scan's images in one order in the viewer ([#1218](https://github.com/washu-tag/scout/issues/1218)) ([d9f3f1b](https://github.com/washu-tag/scout/commit/d9f3f1ba71a86288c4c86ec00d7288cf7930b558))
* keep a project page's session counts in step, and show apps in the launchpad as they load ([#1236](https://github.com/washu-tag/scout/issues/1236)) ([9694ac2](https://github.com/washu-tag/scout/commit/9694ac223ce618cbea7aa4f3f72612cb35826216))
* **launchpad:** end the launchpad session when the browser quits ([#1233](https://github.com/washu-tag/scout/issues/1233)) ([e94e4d5](https://github.com/washu-tag/scout/commit/e94e4d543f4472283208e5f257579933f00b495b))
* **xnat-role-reconciler:** address the [#1209](https://github.com/washu-tag/scout/issues/1209) follow-ups ([#1226](https://github.com/washu-tag/scout/issues/1226)) ([07d85cd](https://github.com/washu-tag/scout/commit/07d85cd39f5f59ee4dad39122355887a008bdd82))


### Performance Improvements

* **data-explorer:** load only as much of a series as the image viewer needs ([#1225](https://github.com/washu-tag/scout/issues/1225)) ([6705605](https://github.com/washu-tag/scout/commit/670560501f93be7edc5ffdf15e2941c0c09635ac))
* **data-explorer:** share connections to XNAT across requests ([#1224](https://github.com/washu-tag/scout/issues/1224)) ([9011f7c](https://github.com/washu-tag/scout/commit/9011f7c265c08a1e24931fbda08b95c7c7895370))
* **report-viewer:** scan each search once and test each evidence pattern once ([#1222](https://github.com/washu-tag/scout/issues/1222)) ([63f0e8b](https://github.com/washu-tag/scout/commit/63f0e8b38b5e6f57240bbd37bdd85e36ccca6a7e))

## [6.0.0](https://github.com/washu-tag/scout/compare/v5.3.0...v6.0.0) (2026-12-17)


### ⚠ BREAKING CHANGES

* **hive-metastore:** build the metastore from Apache Hive 4.2.1 ([#1186](https://github.com/washu-tag/scout/issues/1186))
* **squid:** give each kind of client its own Squid port, and keep other pods off the staging node ([#1160](https://github.com/washu-tag/scout/issues/1160))
* **xnat-role-reconciler:** with enable_xnat: true, make install-auth and make install-xnat need the inventory secrets keycloak_xnat_role_reconciler_svc_client_secret and xnat_role_reconciler_xnat_password, and the reconciler then removes Administrator from linked XNAT accounts whose Keycloak user is not a direct member of /scout-admin, including roles granted by hand; set xnat_role_reconciler_dry_run: true to only log first. Run make install-auth before make install-xnat. See #1103, "What an operator must do".
* enable_playbooks no longer deploys anything, so a site that ran Voilà loses Research Cohorting, RADS, Clinical Follow-up Monitoring and Quality Metrics. The followup dashboard bundle is gone.  The SDK no longer reads KEYCLOAK_VOILA_SVC_CLIENT_ID or X_AUTH_REQUEST_PREFERRED_USERNAME; outside JupyterHub it raises for want of an identity source.

### Features

* a Scout logo that reads in light and dark ([#995](https://github.com/washu-tag/scout/issues/995)) ([a5c2124](https://github.com/washu-tag/scout/commit/a5c21248610a12b16f69384731751576498c129e))
* call the platform XNAT, and show Legacy XNAT only to the legacy-xnat role ([#1182](https://github.com/washu-tag/scout/issues/1182)) ([8439a56](https://github.com/washu-tag/scout/commit/8439a56f20fc260bf491925bd8e2adb1775ccdf8))
* **cert-manager:** publish the internal CA certificate to every namespace ([#1065](https://github.com/washu-tag/scout/issues/1065)) ([3931ff4](https://github.com/washu-tag/scout/commit/3931ff4f252d1078894e559ef568dd16d63d21ef))
* **chat:** add scout knowledge skills for chat and notebook agents ([#1055](https://github.com/washu-tag/scout/issues/1055)) ([3ef4824](https://github.com/washu-tag/scout/commit/3ef482469ec1c6232e34b328c4dfbbdde6b3a5b6))
* **chat:** effort picker, external task model, fewer background tasks ([#1047](https://github.com/washu-tag/scout/issues/1047)) ([9b18cfc](https://github.com/washu-tag/scout/commit/9b18cfc828b469b0bbc994f9df033ac99c67ce29))
* **data-explorer:** add Data Explorer as an optional Scout component ([#1139](https://github.com/washu-tag/scout/issues/1139)) ([44c6277](https://github.com/washu-tag/scout/commit/44c6277d4074fd57cdc520e97a15408e321c70bc))
* **extractor:** opt-in RDS IAM database auth for the ingest clients ([#1158](https://github.com/washu-tag/scout/issues/1158)) ([495a939](https://github.com/washu-tag/scout/commit/495a939369978f9befd941133ee6a636d3c2d4e1))
* follow the OS color scheme in Grafana and JupyterLab ([#996](https://github.com/washu-tag/scout/issues/996)) ([95ec49a](https://github.com/washu-tag/scout/commit/95ec49ade9b35f99936056426440b1fbb6890acb))
* **hive-metastore:** build the metastore from Apache Hive 4.2.1 ([#1186](https://github.com/washu-tag/scout/issues/1186)) ([b2d8571](https://github.com/washu-tag/scout/commit/b2d8571c071f90bc6cca0d1b933dd87d5b890f51))
* **hive-metastore:** opt-in RDS IAM database auth (aws) ([#1188](https://github.com/washu-tag/scout/issues/1188)) ([90ce02c](https://github.com/washu-tag/scout/commit/90ce02cf04f8b5359e637a2685a49df41161bc78))
* **hl7-transformer:** use a Hive 3.1.3 metastore client that also works with Hive 4 ([#1163](https://github.com/washu-tag/scout/issues/1163)) ([13cf79e](https://github.com/washu-tag/scout/commit/13cf79e4c9eac870547480f55d038834c7a30e25))
* **jupyter:** add vs code and coding agents to notebook servers ([#1017](https://github.com/washu-tag/scout/issues/1017)) ([7810d63](https://github.com/washu-tag/scout/commit/7810d63159d3e967ed9260c9badb69062a5f9dc4))
* **keycloak:** apps can send launchpad notices through their fragments ([#1028](https://github.com/washu-tag/scout/issues/1028)) ([fd9e00f](https://github.com/washu-tag/scout/commit/fd9e00f41b848584c0a45a84a28ff660ec19b6c1))
* **keycloak:** name XNAT's URL in the xnat-audience scope as well as xnat ([#1161](https://github.com/washu-tag/scout/issues/1161)) ([ca716a6](https://github.com/washu-tag/scout/commit/ca716a67be422c116f6b8319b0467e9886ca4463))
* **keycloak:** ship the AWS JDBC wrapper for opt-in RDS IAM database auth ([#1005](https://github.com/washu-tag/scout/issues/1005)) ([12610a1](https://github.com/washu-tag/scout/commit/12610a1fb3dcd091fdd4c17bbd74a7a5503f24d5))
* **launchpad:** chips for named users, and a status badge ([#1001](https://github.com/washu-tag/scout/issues/1001)) ([788504b](https://github.com/washu-tag/scout/commit/788504b53164bf03ec1f641155c5f87ba73c8e38))
* **launchpad:** collapse the rail into a menu on narrow screens ([#1031](https://github.com/washu-tag/scout/issues/1031)) ([d4ff3ca](https://github.com/washu-tag/scout/commit/d4ff3ca6d75031d78d67fd49301fe4a67e4bb78a))
* **launchpad:** in-app notices with a bell in the rail ([#1026](https://github.com/washu-tag/scout/issues/1026)) ([4349975](https://github.com/washu-tag/scout/commit/4349975fc4d6d5af4db266ed4fd837d9770e730d))
* **launchpad:** manage site-declared groups from the user console ([#1150](https://github.com/washu-tag/scout/issues/1150)) ([46e098d](https://github.com/washu-tag/scout/commit/46e098dc4a6fc5ff4ab7565a27c891187240fe23))
* **launchpad:** one app bar on launchpad pages, and an app bar standard for apps ([#1036](https://github.com/washu-tag/scout/issues/1036)) ([f5e93d4](https://github.com/washu-tag/scout/commit/f5e93d441106cdd1abd2ef05c6aa3df9fdb0dc3c))
* **launchpad:** open hosts no chip owns and launchpad app addresses inside the launchpad ([#1044](https://github.com/washu-tag/scout/issues/1044)) ([74e5a2c](https://github.com/washu-tag/scout/commit/74e5a2c3407b6650ed17cc636fdba1bf2fd9e82f))
* **launchpad:** open Scout services inside the launchpad ([#997](https://github.com/washu-tag/scout/issues/997)) ([9f1e73f](https://github.com/washu-tag/scout/commit/9f1e73ff743fc2e94b2f3ecca4418d52861c41cf))
* **launchpad:** opt-in RDS IAM auth for the notices database ([#1164](https://github.com/washu-tag/scout/issues/1164)) ([2b040a4](https://github.com/washu-tag/scout/commit/2b040a47df91256d29f880b7bdd8a9b509082fe5))
* **launchpad:** provision in-app notices on both deploy lanes ([#1029](https://github.com/washu-tag/scout/issues/1029)) ([f6fc97d](https://github.com/washu-tag/scout/commit/f6fc97dd531eaf60b020daab6325ce594233f189))
* **launchpad:** show an app's stage as a pill on its chip ([#1144](https://github.com/washu-tag/scout/issues/1144)) ([00711f3](https://github.com/washu-tag/scout/commit/00711f395dfaa09032cf60529de98eec730a8274))
* Pluggable Apps read the lake as themselves through AppPrincipal documents and app views ([#1068](https://github.com/washu-tag/scout/issues/1068)) ([d0c7592](https://github.com/washu-tag/scout/commit/d0c7592630719fd21cc6a76b56c1e5071b9dbc8c))
* remove the Voilà playbooks, the follow-up dashboard bundle, and SDK support for voila token ([#1040](https://github.com/washu-tag/scout/issues/1040)) ([311126f](https://github.com/washu-tag/scout/commit/311126f4cdcdd00606c167d8618331406a202f50))
* **report-viewer:** cache query results in a dedicated Valkey ([#1030](https://github.com/washu-tag/scout/issues/1030)) ([7af7f15](https://github.com/washu-tag/scout/commit/7af7f15cbf2601388a20610738b57a0113906026))
* **report-viewer:** make wide searches usable and filter on every column ([#1121](https://github.com/washu-tag/scout/issues/1121)) ([4839724](https://github.com/washu-tag/scout/commit/4839724bed0b64c9aac6acda45dc821abd1dbb1d))
* **scout-dashboards:** remove the Patients dashboard ([#1080](https://github.com/washu-tag/scout/issues/1080)) ([8132d04](https://github.com/washu-tag/scout/commit/8132d04255ce6e4af1f730fd731b8cb1938f3ddc))
* show the site's name wherever users see one ([#1212](https://github.com/washu-tag/scout/issues/1212)) ([6415fc4](https://github.com/washu-tag/scout/commit/6415fc402c86c7fcab2312f06daf8b3b9698e269))
* **squid:** give each kind of client its own Squid port, and keep other pods off the staging node ([#1160](https://github.com/washu-tag/scout/issues/1160)) ([2dfbd88](https://github.com/washu-tag/scout/commit/2dfbd88a2f97b75e3b868f20393198a6b15118f1))
* **superset:** opt-in RDS IAM auth for the metadata database ([#1162](https://github.com/washu-tag/scout/issues/1162)) ([348c7a6](https://github.com/washu-tag/scout/commit/348c7a6bc12221ee8e92823df5f4eeb525f0ebfc))
* **temporal:** make the scheduled ingest opt-in ([#1007](https://github.com/washu-tag/scout/issues/1007)) ([b7bfca5](https://github.com/washu-tag/scout/commit/b7bfca5904fa8c3d79e203f751a83b81c544a8af))
* **temporal:** opt-in RDS IAM database auth (aws) ([#1157](https://github.com/washu-tag/scout/issues/1157)) ([64f0d6c](https://github.com/washu-tag/scout/commit/64f0d6c65736b47b5bacc62fac865439c66d8056))
* **trino:** admit Trino's HTTPS port from pods labelled as Trino clients ([#1064](https://github.com/washu-tag/scout/issues/1064)) ([166c65b](https://github.com/washu-tag/scout/commit/166c65b705ca227c7c6b155600227ba3c9dd1549))
* **trino:** make the query length limit configurable, default 3,000,000 ([#1087](https://github.com/washu-tag/scout/issues/1087)) ([2f7cb0b](https://github.com/washu-tag/scout/commit/2f7cb0bb6006339ec0125ae53b405d15ad50b24c))
* **xnat-role-reconciler:** add account sync's XNAT and Keycloak clients and rules ([#1176](https://github.com/washu-tag/scout/issues/1176)) ([050e3a0](https://github.com/washu-tag/scout/commit/050e3a078eb6c5e7a27561bb4773d899706e328e))
* **xnat-role-reconciler:** add Grafana alerts ([#1104](https://github.com/washu-tag/scout/issues/1104)) ([92cfde5](https://github.com/washu-tag/scout/commit/92cfde58e6e5cfce59e20e536f65ef8b1932f6ff))
* **xnat-role-reconciler:** add the Ansible role ([#1102](https://github.com/washu-tag/scout/issues/1102)) ([9e54a8d](https://github.com/washu-tag/scout/commit/9e54a8d8d85e129cf67be657d91f7abf0f51e756))
* **xnat-role-reconciler:** add the decision rules and settings ([#1094](https://github.com/washu-tag/scout/issues/1094)) ([44e43c2](https://github.com/washu-tag/scout/commit/44e43c29e01317d91b9c5014a276f3df7e849cd8))
* **xnat-role-reconciler:** add the entry point, image and chart ([#1097](https://github.com/washu-tag/scout/issues/1097)) ([a3f30e7](https://github.com/washu-tag/scout/commit/a3f30e776d355e2d3d49467c795f834fce8ff399))
* **xnat-role-reconciler:** add the Keycloak and XNAT clients and the executor ([#1095](https://github.com/washu-tag/scout/issues/1095)) ([0a9c756](https://github.com/washu-tag/scout/commit/0a9c756cefce065bcf164c8bdbc0ebc78beb7c66))
* **xnat-role-reconciler:** add the worker, report and metrics ([#1096](https://github.com/washu-tag/scout/issues/1096)) ([0207c36](https://github.com/washu-tag/scout/commit/0207c36e8ae4149c4ad82139dd3ac9dcb365ec46))
* **xnat-role-reconciler:** deploy the reconciler with XNAT ([#1103](https://github.com/washu-tag/scout/issues/1103)) ([8e9604d](https://github.com/washu-tag/scout/commit/8e9604d058ab3b2d775bdd3858b4cbcf384ab769))
* **xnat-role-reconciler:** deploy, alert on and test XNAT account sync ([#1178](https://github.com/washu-tag/scout/issues/1178)) ([611ca90](https://github.com/washu-tag/scout/commit/611ca904d8da3b89258e62cfda2609110a437c1b))
* **xnat-role-reconciler:** sync XNAT accounts with Keycloak approval ([#1177](https://github.com/washu-tag/scout/issues/1177)) ([07d1829](https://github.com/washu-tag/scout/commit/07d1829b247c0078a5bc7c6ffb726e88ba98079d))
* **xnat:** add a launchpad chip for XNAT ([#1022](https://github.com/washu-tag/scout/issues/1022)) ([97ad2c6](https://github.com/washu-tag/scout/commit/97ad2c691cc2847ca00ca12759678b6103370a46))
* **xnat:** browser sign-in for desktop tools and scripts that call XNAT's API ([#1034](https://github.com/washu-tag/scout/issues/1034)) ([b445544](https://github.com/washu-tag/scout/commit/b4455445cde9c4769c1269d1e11b8f2548e3f0df))
* **xnat:** declare DICOM SCP receivers in inventory ([#993](https://github.com/washu-tag/scout/issues/993)) ([d6cbde8](https://github.com/washu-tag/scout/commit/d6cbde86756dad33c632ad16694162f7a556d6db))
* **xnat:** give XNAT its own role-owned Postgres cluster ([#1015](https://github.com/washu-tag/scout/issues/1015)) ([8863a7c](https://github.com/washu-tag/scout/commit/8863a7cd6e5043a06fb03b2cbd01f148f137a424))
* **xnat:** let plugins send launchpad notices ([#1205](https://github.com/washu-tag/scout/issues/1205)) ([e16c82b](https://github.com/washu-tag/scout/commit/e16c82bb3e02ca1d38e81f921d828e48051914d2))
* **xnat:** pass extra environment variables to the XNAT container ([#1204](https://github.com/washu-tag/scout/issues/1204)) ([876ae21](https://github.com/washu-tag/scout/commit/876ae21b87a9bb2bb773e62e785512fc393e7959))
* **xnat:** set the site-wide anonymization script from a file the inventory names ([#1032](https://github.com/washu-tag/scout/issues/1032)) ([fda8c8d](https://github.com/washu-tag/scout/commit/fda8c8d4e6da612df7520925d9e5c76462e04b53))
* **xnat:** set XNAT and plugin preferences from inventory ([#1120](https://github.com/washu-tag/scout/issues/1120)) ([f6306cb](https://github.com/washu-tag/scout/commit/f6306cb939d9e5a130854a4f6a5e7b589cf40539))
* **xnat:** set XNAT's DICOM file name template from inventory ([#1078](https://github.com/washu-tag/scout/issues/1078)) ([3124956](https://github.com/washu-tag/scout/commit/3124956012bec92083191964ebe68e4f808c1488))
* **xnat:** sign in again when an XNAT session expires ([#1049](https://github.com/washu-tag/scout/issues/1049)) ([f44886d](https://github.com/washu-tag/scout/commit/f44886d4b0a49eb188819e7aab2592f2403a8fd8))
* **xnat:** turn XNAT's outbound email off by default ([#1148](https://github.com/washu-tag/scout/issues/1148)) ([943909d](https://github.com/washu-tag/scout/commit/943909d596df3016c76b588ba193ca87d0c51d4b))
* **xnat:** upgrade the openid plugin to 2.0.0 ([#1099](https://github.com/washu-tag/scout/issues/1099)) ([f3a04d1](https://github.com/washu-tag/scout/commit/f3a04d1b51a6938185a91a3bd5a8abd216aa1650))
* **xnat:** XNAT chart 5.0.1, and migrating the chart's database ([#1023](https://github.com/washu-tag/scout/issues/1023)) ([d3c01af](https://github.com/washu-tag/scout/commit/d3c01af21f88d831a7324e1d75a91481773372a1))


### Bug Fixes

* "See all" reopens its list, and sign-in pages show Scout's icon ([#1019](https://github.com/washu-tag/scout/issues/1019)) ([3ad7802](https://github.com/washu-tag/scout/commit/3ad7802b8abc8d95f9e0beb9fc46b92fada3b0b2))
* **airgap:** carry and route upstream images for disconnected installs ([#1054](https://github.com/washu-tag/scout/issues/1054)) ([37014ba](https://github.com/washu-tag/scout/commit/37014ba5a5e841cb39a9aebd058eb213ce7f061b))
* **chat:** cap tool results sent to the model ([#1190](https://github.com/washu-tag/scout/issues/1190)) ([c41c7dc](https://github.com/washu-tag/scout/commit/c41c7dcacac16b92581be2fff69ad28ddcac5b93))
* **ci:** fix flaky deploy-and-test-flux (auth) by not restarting k3s ([#1130](https://github.com/washu-tag/scout/issues/1130)) ([377777e](https://github.com/washu-tag/scout/commit/377777ee716b19ad28d58665e68e24cc89f10eb1))
* **ci:** fix flaky smoke-test-analytics by reading probe results from pod logs, stopping compaction in CI and retrying downloads ([#1142](https://github.com/washu-tag/scout/issues/1142)) ([3817dec](https://github.com/washu-tag/scout/commit/3817dec118554e1e28826631cf48b188a14961d0))
* **dcm4chee:** restart the archive on a heap out-of-memory error ([#1154](https://github.com/washu-tag/scout/issues/1154)) ([c2f8581](https://github.com/washu-tag/scout/commit/c2f8581949dedba985ae06da27a81fe560986b98))
* **deps:** update dependency io.temporal:temporal-sdk to v1.41.1 ([#1107](https://github.com/washu-tag/scout/issues/1107)) ([353caa0](https://github.com/washu-tag/scout/commit/353caa0313776dd469c83a72e371580a8d761850))
* **deps:** update dependency org.apache.camel.springboot:camel-spring-boot-dependencies to v4.24.0 ([#1108](https://github.com/washu-tag/scout/issues/1108)) ([cc04c81](https://github.com/washu-tag/scout/commit/cc04c81ee6f8ff3b77f9cae95e997d01ecea11b3))
* **deps:** update temporalversion to v1.41.1 ([#1109](https://github.com/washu-tag/scout/issues/1109)) ([c22ad96](https://github.com/washu-tag/scout/commit/c22ad96102b3d52dd60eb22c9a6d23f0e90d49b8))
* **grafana:** read only the staging values it needs ([#1166](https://github.com/washu-tag/scout/issues/1166)) ([85f01e9](https://github.com/washu-tag/scout/commit/85f01e9b492d6d05724e6d196641efe8342c380b))
* **hl7-transformer:** give reports without patient IDs their own scout_patient_id ([#1038](https://github.com/washu-tag/scout/issues/1038)) ([147f6b3](https://github.com/washu-tag/scout/commit/147f6b339524fbadb27d31b6b923eb23f5518d78)), closes [#1037](https://github.com/washu-tag/scout/issues/1037)
* **hl7-transformer:** ignore the JLine less-pager ReDoS that Spark bundles ([#1033](https://github.com/washu-tag/scout/issues/1033)) ([de228b4](https://github.com/washu-tag/scout/commit/de228b4a0f6cd52a9bdcabe89b27abcdd76b9ff7))
* **hl7-transformer:** keep one Spark session for the worker's lifetime ([#1187](https://github.com/washu-tag/scout/issues/1187)) ([b158f65](https://github.com/washu-tag/scout/commit/b158f65fbd945c9f7b9ef3d87228286eb95a63ce))
* **jupyter:** add socat and Node for Claude Code, turn off VS Code extension telemetry ([#1151](https://github.com/washu-tag/scout/issues/1151)) ([a83d3b6](https://github.com/washu-tag/scout/commit/a83d3b6e2c086ef91baba8535ed9f9481ef9ac4c))
* **jupyter:** cut notebook servers off from the lake's object storage ([#1159](https://github.com/washu-tag/scout/issues/1159)) ([dcbd95a](https://github.com/washu-tag/scout/commit/dcbd95a2ef9f0a45cb147a8887fb11f99bf32e5e))
* **jupyter:** hide home dotfile clutter and configmap internals in vs code explorer ([#1053](https://github.com/washu-tag/scout/issues/1053)) ([a11baa0](https://github.com/washu-tag/scout/commit/a11baa05e95bd0f457aa60f32b793ac6d1bc894c))
* **launchpad:** "See all" no longer flashes the page it last showed ([#1024](https://github.com/washu-tag/scout/issues/1024)) ([70585c1](https://github.com/washu-tag/scout/commit/70585c119c50e530253f494f880154e651a5bccf))
* **launchpad:** one sign-in when Scout's session has ended ([#1039](https://github.com/washu-tag/scout/issues/1039)) ([4adc470](https://github.com/washu-tag/scout/commit/4adc470432dad9248abfd83e39975efd8038719d))
* **launchpad:** rail menus as disclosures that stay on screen ([#1042](https://github.com/washu-tag/scout/issues/1042)) ([1af6ca8](https://github.com/washu-tag/scout/commit/1af6ca80605d1759bb666444c844cad60269fac3)), closes [#1013](https://github.com/washu-tag/scout/issues/1013)
* **notebook:** ignore lazygit Go stdlib CVEs until a fixed release ([#1210](https://github.com/washu-tag/scout/issues/1210)) ([3cf531e](https://github.com/washu-tag/scout/commit/3cf531e17a4983f352f477632384ffc84803bfab))
* **notebook:** ignore the lazygit Go stdlib CVEs until a fixed release ships ([3cf531e](https://github.com/washu-tag/scout/commit/3cf531e17a4983f352f477632384ffc84803bfab))
* **notebook:** ignore two more tar CVEs that code-server bundles ([#1143](https://github.com/washu-tag/scout/issues/1143)) ([7b2964b](https://github.com/washu-tag/scout/commit/7b2964b76dc53c529af8e0c4308b4b2ab2f43d35))
* **notebook:** upgrade login.defs and passwd for CVE-2026-150246 ([#1214](https://github.com/washu-tag/scout/issues/1214)) ([f3d6458](https://github.com/washu-tag/scout/commit/f3d6458398df6f90a0065d381100689e4cf0e4a8))
* **oauth2-proxy:** keep parallel sign-ins in separate CSRF cookies ([#1146](https://github.com/washu-tag/scout/issues/1146)) ([a95aa10](https://github.com/washu-tag/scout/commit/a95aa10d5c52c2591d30b54051a6095d286a8d5a))
* **opa:** deny Delta metadata tables to everyone but Report Viewer ([#1073](https://github.com/washu-tag/scout/issues/1073)) ([afdc7bc](https://github.com/washu-tag/scout/commit/afdc7bc713c66ebad3735ce601852ec65b314a05))
* **open-webui:** install the chart from its OCI copy ([#1193](https://github.com/washu-tag/scout/issues/1193)) ([3ac2e57](https://github.com/washu-tag/scout/commit/3ac2e57a76ed54e08d2012897bfb021fa7731f99))
* **open-webui:** stop the false embedding error on chat uploads ([#1084](https://github.com/washu-tag/scout/issues/1084)) ([2b5eeef](https://github.com/washu-tag/scout/commit/2b5eeef608c90b2b4637255ab68cc7ae632f5f8c))
* **report-viewer:** cap opentelemetry-api below 1.46 for fastapi 0.162 ([#1085](https://github.com/washu-tag/scout/issues/1085)) ([8b56d5d](https://github.com/washu-tag/scout/commit/8b56d5dc444e0e8d078638f48d03fc64d8f5ec39))
* **report-viewer:** read the right ID column from uploaded CSVs ([#1052](https://github.com/washu-tag/scout/issues/1052)) ([ee862c4](https://github.com/washu-tag/scout/commit/ee862c4e38e737d240b746701a9386b8e17846fe))
* **report-viewer:** rebuild the apt upgrade layer for OpenSSL 3.5.10 ([#1082](https://github.com/washu-tag/scout/issues/1082)) ([d56a718](https://github.com/washu-tag/scout/commit/d56a718244c8642a986424db2916e48648456a97))
* **report-viewer:** send active filters and dropped report count with pluggable-app actions ([#999](https://github.com/washu-tag/scout/issues/999)) ([d91e4b9](https://github.com/washu-tag/scout/commit/d91e4b991dd1ae7baf279b42a616b5e0755dc06e))
* **report-viewer:** tooltip on every ellipsized cell; glibc fix for CVE-2026-136270 ([#1155](https://github.com/washu-tag/scout/issues/1155)) ([e376af1](https://github.com/washu-tag/scout/commit/e376af1fb6e37cb6cf9b1322509b90d268de5cf8))
* **scout-knowledge:** list reports with one any_match per condition, not reports_dx ([#1201](https://github.com/washu-tag/scout/issues/1201)) ([b873db4](https://github.com/washu-tag/scout/commit/b873db48988baed857ef2e57323bb1569cdfc43c))
* **security:** bump code-server to 4.149.0 and ignore the tar CVE it still ships ([#1098](https://github.com/washu-tag/scout/issues/1098)) ([5979547](https://github.com/washu-tag/scout/commit/59795479b43e03f2fa8ed52768c56920b8e7a5c2))
* **security:** ignore the Keycloak base image's sqlite-libs CVEs ([#1061](https://github.com/washu-tag/scout/issues/1061)) ([3e9630b](https://github.com/washu-tag/scout/commit/3e9630be5ac7ede5c4c55ecc524880cf3cc7df47))
* **security:** ignore two more tar CVEs that code-server bundles ([7b2964b](https://github.com/washu-tag/scout/commit/7b2964b76dc53c529af8e0c4308b4b2ab2f43d35))
* **security:** renew the expired Spark and Keycloak Trivy exceptions ([#1059](https://github.com/washu-tag/scout/issues/1059)) ([0389b81](https://github.com/washu-tag/scout/commit/0389b813dcdaa7318b0b1c8b678c46bfb71b7da3))
* **security:** take Alpine's BusyBox fix and Debian's zstd fix, and skip the layer cache on forced rebuilds ([#1086](https://github.com/washu-tag/scout/issues/1086)) ([9beb8df](https://github.com/washu-tag/scout/commit/9beb8df12c9eedc027ab97f0379203c1610a08b8))
* **squid:** serve only the cluster nodes, and match allowlisted domains by name only ([#1131](https://github.com/washu-tag/scout/issues/1131)) ([e9dacad](https://github.com/washu-tag/scout/commit/e9dacad61bef7664a59c3fca04814256637fa814))
* **superset:** configure init images before Helm hooks ([#972](https://github.com/washu-tag/scout/issues/972)) ([8434c02](https://github.com/washu-tag/scout/commit/8434c02d070fc382abc63482159297cdb5c41bbb))
* **superset:** mint an RDS IAM token for every metadata DB connection ([#1196](https://github.com/washu-tag/scout/issues/1196)) ([f8cc467](https://github.com/washu-tag/scout/commit/f8cc467cdd5017146423b888cef546799ad7de67))
* **superset:** upgrade login, passwd, glibc and zstd for three Debian CVEs ([#1215](https://github.com/washu-tag/scout/issues/1215)) ([7a3cdf1](https://github.com/washu-tag/scout/commit/7a3cdf1c0b30d42a93f7b3d3fa40979345ef49f9))
* take Debian's glibc fix in the reconciler images (CVE-2026-136270) ([e3f8353](https://github.com/washu-tag/scout/commit/e3f8353c5b6f532a8a4375e15e213371ac6760ae))
* take Debian's zstd fix in report-viewer and the fragment reconciler (CVE-2026-124851) ([3e052d2](https://github.com/washu-tag/scout/commit/3e052d201f0cc57fe160013622e2e66b541d9fcf))
* take the glibc and dbus fixes in two images, and retry the haul upload ([#1192](https://github.com/washu-tag/scout/issues/1192)) ([adba6ff](https://github.com/washu-tag/scout/commit/adba6ff921fd980882b6f2181ffb3e4d97ea7c11))
* **traefik:** stop allowing WebSockets to any host ([#994](https://github.com/washu-tag/scout/issues/994)) ([91154c6](https://github.com/washu-tag/scout/commit/91154c6762cef2e30ebf5b6ae8920267d68a1d3e))
* **trino:** limit the JMX exporter to the beans the dashboard reads, and bound its memory ([#1168](https://github.com/washu-tag/scout/issues/1168)) ([d14dfa0](https://github.com/washu-tag/scout/commit/d14dfa09114237e28dd47fdd75a4b3fb51fff79c))
* upgrade login.defs and passwd for CVE-2026-150246 in the python:3.12-slim images ([#1208](https://github.com/washu-tag/scout/issues/1208)) ([99da844](https://github.com/washu-tag/scout/commit/99da84486260f2051c509a2c5e4e0b77ff7e769e))
* **xnat-role-reconciler:** give background work a share of XNAT time while XNAT is slow ([#1149](https://github.com/washu-tag/scout/issues/1149)) ([786b457](https://github.com/washu-tag/scout/commit/786b457852ed3cb7a1a932620894e94c5782b310))
* **xnat:** reject site IDs that XNAT would refuse ([4453e43](https://github.com/washu-tag/scout/commit/4453e4398d18747b175795f104bc2c2decfa952e))
* **xnat:** validate xnat_site_id before first boot ([#1021](https://github.com/washu-tag/scout/issues/1021)) ([4453e43](https://github.com/washu-tag/scout/commit/4453e4398d18747b175795f104bc2c2decfa952e))
* **xnat:** wait for the admin account and keep secrets out of REST API output ([#1101](https://github.com/washu-tag/scout/issues/1101)) ([82688ac](https://github.com/washu-tag/scout/commit/82688ac703e43fd353dfd75971f1253ccae4ad72))

## [5.3.0](https://github.com/washu-tag/scout/compare/v5.2.0...v5.3.0) (2026-11-16)


### Features

* **ansible:** Add install telepresence ansible playbook ([#935](https://github.com/washu-tag/scout/issues/935)) ([99cdd46](https://github.com/washu-tag/scout/commit/99cdd4622e7e8cc52713025a2afbbc79a2f51d63))
* **pluggable-apps:** give an app's registry logins only to its own pods ([#983](https://github.com/washu-tag/scout/issues/983)) ([79cd0b5](https://github.com/washu-tag/scout/commit/79cd0b5cadd67fc2787274635aff2b78bf3b2289))
* **pluggable-apps:** install site apps with Ansible or GitOps ([#945](https://github.com/washu-tag/scout/issues/945)) ([d67bfcb](https://github.com/washu-tag/scout/commit/d67bfcb6679eb50d11a2f8024479f9c8b694e14d))
* **report-viewer:** allow date columns to be formatted in the report viewer ([#969](https://github.com/washu-tag/scout/issues/969)) ([373b286](https://github.com/washu-tag/scout/commit/373b286c2fb2171d89ca812c54ea97fac765abd9))
* **report-viewer:** show extra SQL columns in the search viewer ([#953](https://github.com/washu-tag/scout/issues/953)) ([5e3da23](https://github.com/washu-tag/scout/commit/5e3da239a9f22f2ad045a01e46829669a161801e))
* **xnat:** install XNAT plugins from private S3 ([#957](https://github.com/washu-tag/scout/issues/957)) ([957579d](https://github.com/washu-tag/scout/commit/957579dbdc6927295747c8396bb0bfb48610f89f))
* **xnat:** require xnat-access at XNAT browser sign-in ([#980](https://github.com/washu-tag/scout/issues/980)) ([971d0ab](https://github.com/washu-tag/scout/commit/971d0abb8b2f1cf44dcf4489be210adb1497b048))


### Bug Fixes

* **apps:** wait for Open WebUI and XNAT readiness ([#990](https://github.com/washu-tag/scout/issues/990)) ([35121f2](https://github.com/washu-tag/scout/commit/35121f2ad22ba7fbaf84bdb878fee104e36cc752))
* **chat:** move Open WebUI and Ollama to builds that reject the compromised CA chain ([#981](https://github.com/washu-tag/scout/issues/981)) ([83e96ba](https://github.com/washu-tag/scout/commit/83e96ba66c5bb39858ad61c1f506da954698e685))
* **ci:** preserve artifacts across failed-job reruns ([#906](https://github.com/washu-tag/scout/issues/906)) ([2f3885a](https://github.com/washu-tag/scout/commit/2f3885aaab8129edb3e943afcba20574bb50d429))
* clear the remaining compromised-CA trust in Scout images and on-prem pins ([#971](https://github.com/washu-tag/scout/issues/971)) ([7040815](https://github.com/washu-tag/scout/commit/70408154f395846a8b176c380d7ab1239f3c0164))
* **dcm4chee:** pin the db image by digest ([#954](https://github.com/washu-tag/scout/issues/954)) ([5a7e132](https://github.com/washu-tag/scout/commit/5a7e132fb8ff0a234739e7ddf22e7bb751a15269))
* **dcm4chee:** route the DICOM LoadBalancer only to the arc pod ([#956](https://github.com/washu-tag/scout/issues/956)) ([77707c1](https://github.com/washu-tag/scout/commit/77707c101c0ad43e16773e98a2cd36d559d66c1e))
* **deps:** update dependency fastapi to &lt;0.163 ([#962](https://github.com/washu-tag/scout/issues/962)) ([b0e361a](https://github.com/washu-tag/scout/commit/b0e361ab9e9a8b2f6652232794337fe0304f39b7))
* **harbor:** move Harbor to 2.15.5, which rejects the compromised CA chain ([22874ee](https://github.com/washu-tag/scout/commit/22874ee18fb7c36f625fc7b42b2b3d604a293a57))
* **harbor:** prevent Helm-only rollback after database migrations ([#989](https://github.com/washu-tag/scout/issues/989)) ([c5b583a](https://github.com/washu-tag/scout/commit/c5b583ac429f047d178c920f47f8b1d09bff7037))
* **minio:** stop the operator racing the IAM bootstrap Job ([#949](https://github.com/washu-tag/scout/issues/949)) ([050ed59](https://github.com/washu-tag/scout/commit/050ed596aa38006270a0640120604e945f2ffe9c))
* move Temporal, oauth2-proxy and XNAT to builds that reject the compromised CA chain ([#968](https://github.com/washu-tag/scout/issues/968)) ([e50fa37](https://github.com/washu-tag/scout/commit/e50fa37f74a8b702b8e0d43348bb1f4dcaefec8e))
* **nexus:** let Nexus 3.98 run the chart's config scripts ([#988](https://github.com/washu-tag/scout/issues/988)) ([bdb1ab7](https://github.com/washu-tag/scout/commit/bdb1ab780d87ec9aa4f30fda96392e7f11473d29))
* **ollama:** prepare read-only shared model storage ([#984](https://github.com/washu-tag/scout/issues/984)) ([10384f1](https://github.com/washu-tag/scout/commit/10384f1eb2ababb29227e7aedcdbc3521217b757))

## [5.2.0](https://github.com/washu-tag/scout/compare/v5.1.1...v5.2.0) (2026-11-04)


### Features

* **open-webui:** add external LLM API connections with token refresh ([#939](https://github.com/washu-tag/scout/issues/939)) ([719a052](https://github.com/washu-tag/scout/commit/719a052782e49a8d34b9c55919493d6961e4ed51))
* **report-viewer:** discover search actions other charts publish ([#934](https://github.com/washu-tag/scout/issues/934)) ([4bb63af](https://github.com/washu-tag/scout/commit/4bb63afbb5bbff0ec84b6de76fcba79f206b2c64))


### Bug Fixes

* **images:** clear fixable Trivy CVEs blocking release, bump deps we own, suppress upstream-bundled guava and snappy ([7604233](https://github.com/washu-tag/scout/commit/7604233181d60a063d7b24432f2e0f0fceecf940))
* **images:** clear fixable Trivy CVEs blocking the 5.2.0 release ([#947](https://github.com/washu-tag/scout/issues/947)) ([7604233](https://github.com/washu-tag/scout/commit/7604233181d60a063d7b24432f2e0f0fceecf940))
* **opa:** bump to 1.21.4 to stop trusting the compromised CA chain (CVE-2026-91403) ([#938](https://github.com/washu-tag/scout/issues/938)) ([996bcb7](https://github.com/washu-tag/scout/commit/996bcb76a68a19a991070548d29188fd253bc99a))
* **release:** version xnat-explore-poc and catch missing images in ci ([#943](https://github.com/washu-tag/scout/issues/943)) ([5352ffc](https://github.com/washu-tag/scout/commit/5352ffcbecbba4ad232dc275dc94744f20ae2e18))
* **valkey:** Recreate strategy on its persistent volume, upgraded client-side ([#937](https://github.com/washu-tag/scout/issues/937)) ([8d374bc](https://github.com/washu-tag/scout/commit/8d374bc15691e1dce11ef648f2c4ea943af136d6))

## [5.1.1](https://github.com/washu-tag/scout/compare/v5.1.0...v5.1.1) (2026-10-26)


### Bug Fixes

* **ci:** build xnat-explore-poc from the producer plan; patch notebook curl ([#896](https://github.com/washu-tag/scout/issues/896)) ([429197c](https://github.com/washu-tag/scout/commit/429197c8a980e22afb7a9825b07f115c6741ea72))
* **ci:** remove dead apache2-utils install from e2e and smoke jobs ([#890](https://github.com/washu-tag/scout/issues/890)) ([f71166c](https://github.com/washu-tag/scout/commit/f71166c92c0cbcc7d39aeff3f5c59f12177232f8))
* **images:** stop trusting the compromised CA chain (CVE-2026-91403) ([#929](https://github.com/washu-tag/scout/issues/929)) ([e73f673](https://github.com/washu-tag/scout/commit/e73f67392f11e3406a1c6be47b0064f5ad796a52))
* **onprem:** harden bootstrap and optional application provisioning ([#888](https://github.com/washu-tag/scout/issues/888)) ([a020afe](https://github.com/washu-tag/scout/commit/a020afef432cca00bc201d4d9b972299948a8417))
* **scout-notebook:** bump brotli past GHSA-9v8h-qqgm-4m35 ([#932](https://github.com/washu-tag/scout/issues/932)) ([a9cc5c6](https://github.com/washu-tag/scout/commit/a9cc5c687513638a25b3903f99011a834f27c48b))
* **scout-notebook:** bump certifi past GHSA-6q48-6c7w-9gw2 ([#918](https://github.com/washu-tag/scout/issues/918)) ([2a0f850](https://github.com/washu-tag/scout/commit/2a0f850a052d23fefe520a5929e8ef700e81d5e0))
* **superset:** forward shutdown signals to server and worker ([#930](https://github.com/washu-tag/scout/issues/930)) ([7b061c6](https://github.com/washu-tag/scout/commit/7b061c6a030977e7ed68f39e4caa02a90ec7e92c))
* **xnat:** provide compliant default value for XNAT site id ([#917](https://github.com/washu-tag/scout/issues/917)) ([0db5203](https://github.com/washu-tag/scout/commit/0db52032483c61b0b64b6d85c70191b8d9a17787))

## [5.1.0](https://github.com/washu-tag/scout/compare/v5.0.0...v5.1.0) (2026-10-14)


### Features

* **deploy:** on-prem secret contract as code ([#787](https://github.com/washu-tag/scout/issues/787)) ([6967efc](https://github.com/washu-tag/scout/commit/6967efca5bd4120845401897c1cc8bc6199565bc))
* **keycloak-fragment-reconciler:** add client scopes for xnat token access ([#868](https://github.com/washu-tag/scout/issues/868)) ([8072d72](https://github.com/washu-tag/scout/commit/8072d72af23c6d541be821406cf304275fac753a))
* **monitoring:** add monitoring for pluggable apps ([#770](https://github.com/washu-tag/scout/issues/770)) ([fbb2db0](https://github.com/washu-tag/scout/commit/fbb2db00b1aca006b7e5782224634187fcd37ed0))
* **report-viewer:** derive match evidence from the search sql ([#849](https://github.com/washu-tag/scout/issues/849)) ([55f13eb](https://github.com/washu-tag/scout/commit/55f13eb60d5a38d75edce27704ce72e4e8e06393))
* **report-viewer:** Extensible report-viewer Buttons ([#785](https://github.com/washu-tag/scout/issues/785)) ([3d39884](https://github.com/washu-tag/scout/commit/3d39884ce10418f405f77bd7a7552363d623bc53))
* **report-viewer:** highlight sql in explain search panel ([#866](https://github.com/washu-tag/scout/issues/866)) ([0ec3764](https://github.com/washu-tag/scout/commit/0ec376430f9948e56287f99b0dbcb2fa68e3ae7d))
* **voila:** playbooks behind an ALB-OIDC edge ([#851](https://github.com/washu-tag/scout/issues/851)) ([82d5827](https://github.com/washu-tag/scout/commit/82d5827e3f5b5c1261008bcdc3ae8f3e504f0819))


### Bug Fixes

* **build:** stop gradlew.bat line-ending churn from Dependabot ([#852](https://github.com/washu-tag/scout/issues/852)) ([69d4e9b](https://github.com/washu-tag/scout/commit/69d4e9baed61da8652f12c81706ac13b968d9438))
* **chat:** pass the chart spec as a string so bad specs are retried ([#850](https://github.com/washu-tag/scout/issues/850)) ([dedfa4a](https://github.com/washu-tag/scout/commit/dedfa4ab693be5a1ec0b4e57ccaddacaf73172c6))
* **deps:** patch spring-webflux, lz4-java, and log4j-api CVEs ([#854](https://github.com/washu-tag/scout/issues/854)) ([5948ac3](https://github.com/washu-tag/scout/commit/5948ac36f3ac2a18d9277314c480f59482475a89))
* **hl7-listener:** deploy with make all, quiet spurious alerts ([#774](https://github.com/washu-tag/scout/issues/774)) ([c0718fb](https://github.com/washu-tag/scout/commit/c0718fb4d473f045b7104d22220f3550de48ed13))
* **hl7-listener:** retry a failed batch instead of skipping it ([#813](https://github.com/washu-tag/scout/issues/813)) ([4a80709](https://github.com/washu-tag/scout/commit/4a807093a202774071803adf4a42d7f411ece30b))
* keep backend keep-alive above reverse-proxy idle timeouts ([#766](https://github.com/washu-tag/scout/issues/766)) ([401db85](https://github.com/washu-tag/scout/commit/401db8545b709871b7c72db3868e195c9eb3688b))
* **open-webui:** re-login on stale OWUI token ([#855](https://github.com/washu-tag/scout/issues/855)) ([88ee7fa](https://github.com/washu-tag/scout/commit/88ee7fa4609f2ff400ae748949d3c5fa398b265f))
* **open-webui:** renew a stale chat token instead of reporting it ([#805](https://github.com/washu-tag/scout/issues/805)) ([4cac311](https://github.com/washu-tag/scout/commit/4cac311858629f80af14aa1113ad1f18b9fcec5a))
* **open-webui:** skip oauth2-proxy-error on api routes so stale OWUI tokens do not 500 ([88ee7fa](https://github.com/washu-tag/scout/commit/88ee7fa4609f2ff400ae748949d3c5fa398b265f))
* **report-viewer:** fix ActionsToolbar wrap/collapse behavior ([#873](https://github.com/washu-tag/scout/issues/873)) ([1e48a3f](https://github.com/washu-tag/scout/commit/1e48a3f44cd09bc09fa4b21a0acdb971b4cfc3fb))
* **report-viewer:** suppress unfixable trivy cves ([#811](https://github.com/washu-tag/scout/issues/811)) ([d011c77](https://github.com/washu-tag/scout/commit/d011c773468eebd2d930761216a97b1aa28114fa))
* **security:** address jackson-databind CVE-2026-68497 ([#777](https://github.com/washu-tag/scout/issues/777)) ([c328313](https://github.com/washu-tag/scout/commit/c32831387352cfdb4e6aedae140bf8a8a47086af))
* **security:** update image dependencies and scope upstream exceptions ([#812](https://github.com/washu-tag/scout/issues/812)) ([280913b](https://github.com/washu-tag/scout/commit/280913b95b461d652711997a3ae595cf5b9b153f))
* **security:** upgrade openssl and pyjwt to clear new Trivy findings ([#780](https://github.com/washu-tag/scout/issues/780)) ([5c59868](https://github.com/washu-tag/scout/commit/5c59868434f30df79bdf2da53eb0c6078ba3a750))


### Performance Improvements

* **report-viewer:** read reports with IN instead of contains ([#864](https://github.com/washu-tag/scout/issues/864)) ([caa8a99](https://github.com/washu-tag/scout/commit/caa8a99c076bd8ae2c94672d090b52ae8b3a982a))
* speed up CI deploy and ingest-test jobs ([#773](https://github.com/washu-tag/scout/issues/773)) ([77d43c0](https://github.com/washu-tag/scout/commit/77d43c024248a8c250e470c31fd71583dfe9e835))

## [5.0.0](https://github.com/washu-tag/scout/compare/v4.3.0...v5.0.0) (2026-09-25)


### ⚠ BREAKING CHANGES

* **versions:** the CNPG cluster now pins ghcr.io/cloudnative-pg/postgresql:18.3-system-trixie. If a cluster's spec.imageName isn't an 18.x-system-trixie image (clusters created under CNPG 1.27.0 or earlier run 16.x or 17.x on Debian bullseye), upgrade it to 18 before deploying this: CNPG doesn't support the cross-distribution major upgrade the pin would request.
* **keycloak:** Swap realm source from ansible to chart + do not render client secrets into template ([#732](https://github.com/washu-tag/scout/issues/732))

### Features

* **aws:** Keycloak IdP chooser, per-host logout, realm site-values hook, Temporal UI auth parity, report-viewer forwarded token ([#762](https://github.com/washu-tag/scout/issues/762)) ([5288d30](https://github.com/washu-tag/scout/commit/5288d306862d04541d36f3469a2c8230cb5de339))
* **deploy:** Postgres-only data tier (RDS in aws) + Temporal on Postgres ([#719](https://github.com/washu-tag/scout/issues/719)) ([3f9fddf](https://github.com/washu-tag/scout/commit/3f9fddf7810cb8b1b58798892ca96680a310ea4a))
* **keycloak:** Swap realm source from ansible to chart + do not render client secrets into template ([#732](https://github.com/washu-tag/scout/issues/732)) ([864e091](https://github.com/washu-tag/scout/commit/864e0915a7424c3cb069ee55ca312ba11905987f))
* **reconciler:** Add keycloak fragment reconciler service ([#745](https://github.com/washu-tag/scout/issues/745)) ([335b954](https://github.com/washu-tag/scout/commit/335b9549b6f6bcf5bad18978336caf03c87c10ca))
* **versions:** keep every copy of a pinned version in sync ([#761](https://github.com/washu-tag/scout/issues/761)) ([a09db6f](https://github.com/washu-tag/scout/commit/a09db6f7dd7bc52e41170d2791ce083f1278355c)), closes [#748](https://github.com/washu-tag/scout/issues/748)
* **xnat:** turn on openid auto-login and unified logout, bump XNAT versions ([#754](https://github.com/washu-tag/scout/issues/754)) ([3ab646c](https://github.com/washu-tag/scout/commit/3ab646c5cdccb2f0273ec7106314d01e9d65d9fc))


### Bug Fixes

* **aws:** working aws-mode ingest, per-site S3 SSE, logout and ALB health checks ([#758](https://github.com/washu-tag/scout/issues/758)) ([f0e8b57](https://github.com/washu-tag/scout/commit/f0e8b57a9406259758c3c86fe012d33fd390c9ae))
* **chat:** fix dropped tool calls and untyped charts, and move legend wiring server-side ([#736](https://github.com/washu-tag/scout/issues/736)) ([63161d2](https://github.com/washu-tag/scout/commit/63161d2c7f4cd03468112d3f200f63c6422ee1a9))
* **ci:** scan every image on the release PR ([#726](https://github.com/washu-tag/scout/issues/726)) ([fb2f3f7](https://github.com/washu-tag/scout/commit/fb2f3f76f620caf3fe3a39f36e753114dd84b11e))
* **ci:** skip verify-cosign-pubkey on Dependabot PRs ([#728](https://github.com/washu-tag/scout/issues/728)) ([93c6720](https://github.com/washu-tag/scout/commit/93c6720f1ba763b241a04e441686159c5feb55a6))
* **hl7-listener:** Kafka record keys and unbounded batch cadence, on Spring Boot 4 / Camel 4.22 ([#742](https://github.com/washu-tag/scout/issues/742)) ([0844b56](https://github.com/washu-tag/scout/commit/0844b567add3c1c64a319bc79ea4fc72574b7575))
* **keycloak:** request SSE-S3 when publishing the OPA bundle to AWS S3 ([#747](https://github.com/washu-tag/scout/issues/747)) ([1c3d92a](https://github.com/washu-tag/scout/commit/1c3d92a1bd3b575a6cf0011fad500010ee20a7e5))
* **keycloak:** suppress bcprov-jdk18on CVEs pending upstream Keycloak fix ([#757](https://github.com/washu-tag/scout/issues/757)) ([bc82b92](https://github.com/washu-tag/scout/commit/bc82b92c04ac17f25c77e29da63e78098c65ec25))
* **keycloak:** suppress freemarker CVE, no fix upstream yet ([#764](https://github.com/washu-tag/scout/issues/764)) ([a3b485d](https://github.com/washu-tag/scout/commit/a3b485dbe93b66775857dbeb1369aa962f44be2b))
* **minio:** pull the server and client images from the PGSTY Silo fork ([#759](https://github.com/washu-tag/scout/issues/759)) ([eefa283](https://github.com/washu-tag/scout/commit/eefa2832b6618bfd0548f5e6ce9435c46b861630))
* **open-webui:** turn off OWUI release notes, bump owui and ollama ([#751](https://github.com/washu-tag/scout/issues/751)) ([8ed3597](https://github.com/washu-tag/scout/commit/8ed359709d03fc464c78ae926b01fcd9a3ecaf6a))
* **orthanc:** omit spec.postgresql when no cluster parameters are set ([#738](https://github.com/washu-tag/scout/issues/738)) ([1e4caf7](https://github.com/washu-tag/scout/commit/1e4caf7cf85cab5631240a6f390edcaeb8359b37))
* **release:** set chart version and appVersion at package time, not in Chart.yaml ([#729](https://github.com/washu-tag/scout/issues/729)) ([51387dc](https://github.com/washu-tag/scout/commit/51387dcad7ed807ed7eef0d636cad292993f4d83))
* remediate fixable Trivy CVEs across extractor, scout-notebook, and report-viewer images ([10c0bf6](https://github.com/washu-tag/scout/commit/10c0bf6f9056867a129f0ca71235de9f95967f41))
* remediate fixable Trivy CVEs across five images ([#744](https://github.com/washu-tag/scout/issues/744)) ([10c0bf6](https://github.com/washu-tag/scout/commit/10c0bf6f9056867a129f0ca71235de9f95967f41))
* **s3:** request SSE-S3 on the remaining AWS S3 write paths ([#750](https://github.com/washu-tag/scout/issues/750)) ([0179c8e](https://github.com/washu-tag/scout/commit/0179c8eb45135bda9a05d9b8b3bcfd5be7690fcd))
* **scout-notebook:** pin jupyter_server above base to clear trivy finding ([#753](https://github.com/washu-tag/scout/issues/753)) ([7e5fd1f](https://github.com/washu-tag/scout/commit/7e5fd1f23af3af1af874adf93a8ef3e5dabeb0a3))
* **traefik:** raise websecure readTimeout to 1h to allow large uploads to XNAT over http ([#691](https://github.com/washu-tag/scout/issues/691)) ([b1cb70e](https://github.com/washu-tag/scout/commit/b1cb70e97c919904fefb4cb122e39a92aeae70f0))
* two aws-mode deploy blockers (chart env quoting + OPA bundle IRSA) ([#741](https://github.com/washu-tag/scout/issues/741)) ([0333369](https://github.com/washu-tag/scout/commit/0333369be83d32ca0b9dc8ecc840a286f0a02600))


### Performance Improvements

* **report-viewer:** drop the count scan, add progress bar, and cancel and abandoned queries ([#749](https://github.com/washu-tag/scout/issues/749)) ([72bb900](https://github.com/washu-tag/scout/commit/72bb900102ce75e8a12e8d28aed0488725b13a1e))

## [4.3.0](https://github.com/washu-tag/scout/compare/v4.2.0...v4.3.0) (2026-09-08)


### Features

* **deploy:** add launchpad to the GitOps deploy base ([#708](https://github.com/washu-tag/scout/issues/708)) ([4366e06](https://github.com/washu-tag/scout/commit/4366e061339e14568c006d51da757c1d30cc3c75))
* **keycloak:** manage the scout realm declaratively with keycloak-config-cli ([#698](https://github.com/washu-tag/scout/issues/698)) ([31a69ec](https://github.com/washu-tag/scout/commit/31a69ec48649c84c2ece8d64b34541877a514480))
* **report-viewer:** add chat driven charting ([#718](https://github.com/washu-tag/scout/issues/718)) ([18c5319](https://github.com/washu-tag/scout/commit/18c531961c68ad902be4e1922c31e5fa8acd0fbd))


### Bug Fixes

* **cassandra:** drop the single-node rack name so the datacenter adopts its PVC in place ([#700](https://github.com/washu-tag/scout/issues/700)) ([5e56905](https://github.com/washu-tag/scout/commit/5e56905b1212d2a822f3632ad5fd604b5ec24ce3))
* **deploy:** make mode sets siblings under modes/ (path: ./flux recursion fix) ([#709](https://github.com/washu-tag/scout/issues/709)) ([1e7d1c7](https://github.com/washu-tag/scout/commit/1e7d1c74f36804307911a182740214311c14f4a4))
* Drop kafka pin to 4.3.0 for compatibility with 1.1.0 of operator ([#694](https://github.com/washu-tag/scout/issues/694)) ([bea19b7](https://github.com/washu-tag/scout/commit/bea19b713eb1a020ebbc08ef9473b2deb8c79327))
* **extractor:** force libssl3/libcrypto3 security upgrade in base image ([#696](https://github.com/washu-tag/scout/issues/696)) ([2669c6a](https://github.com/washu-tag/scout/commit/2669c6ac555287b06cd29991ea6129a181555c55))
* **extractor:** loosen refresh-views heartbeat timeout ([#695](https://github.com/washu-tag/scout/issues/695)) ([464c560](https://github.com/washu-tag/scout/commit/464c560cb74fcab049ccabf86b5a07cf061608f8))
* **hl7-listener:** archive unparseable frames and stop alerting on transient gaps ([#720](https://github.com/washu-tag/scout/issues/720)) ([c5dce1f](https://github.com/washu-tag/scout/commit/c5dce1f0495d0a90f12dada3abb5ad57475b48fd))
* **hl7-listener:** stop discarding messages that fail HL7 content validation ([#707](https://github.com/washu-tag/scout/issues/707)) ([fdedd53](https://github.com/washu-tag/scout/commit/fdedd53d09a4e6203f40727c79e8f141a8b88127))
* Narrow superset role from Alpha to Gamma ([#703](https://github.com/washu-tag/scout/issues/703)) ([2b53bd1](https://github.com/washu-tag/scout/commit/2b53bd1b6602d90f758d9aadace081fb06cd5607))
* **release:** also alias the scout-config artifact to the release version ([#689](https://github.com/washu-tag/scout/issues/689)) ([ac06200](https://github.com/washu-tag/scout/commit/ac06200eab8792a2aab00577f067eda7c647909d))
* **release:** clear the autorelease label after tagging ([#714](https://github.com/washu-tag/scout/issues/714)) ([c5796ab](https://github.com/washu-tag/scout/commit/c5796ab1dd7f66e2eea3750792546109f52f01b5))
* **release:** docker/login-action in publish-charts so cosign can auth to ghcr ([#688](https://github.com/washu-tag/scout/issues/688)) ([4189154](https://github.com/washu-tag/scout/commit/4189154f3a2b4d982745e529c38dee774b87f34b))
* resolve fixable Trivy CVEs across keycloak, hl7-listener, launchpad, report-viewer  ([#706](https://github.com/washu-tag/scout/issues/706)) ([2699d4b](https://github.com/washu-tag/scout/commit/2699d4b41f37d81e2cb210f866b9eab09db87b01))

## [4.2.0](https://github.com/washu-tag/scout/compare/v4.1.0...v4.2.0) (2026-08-25)


### Features

* couple scout-dashboards appVersion to the superset image version ([#610](https://github.com/washu-tag/scout/issues/610)) ([daf4373](https://github.com/washu-tag/scout/commit/daf43736ec3b6f13dbd7f9233fee483c0071338e))
* couple temporal-bootstrap and hive-metastore appVersion to their image versions ([#617](https://github.com/washu-tag/scout/issues/617)) ([d126b08](https://github.com/washu-tag/scout/commit/d126b0805da6bdaf40daad07bffd6d55451dc2b5))
* **deploy:** Phase 3 GitOps deploy base — 24 Kustomize bases + Flux DAG (unconsumed) ([#639](https://github.com/washu-tag/scout/issues/639)) ([98e5758](https://github.com/washu-tag/scout/commit/98e5758ab6ceace844dcc2a6f143085113d8497a))
* **deploy:** service-mode flip — on-prem MinIO/Traefik vs aws S3+IRSA/ALB-OIDC (ADR 0035) ([#679](https://github.com/washu-tag/scout/issues/679)) ([af601e4](https://github.com/washu-tag/scout/commit/af601e48ef75a345c0e1237785a9a238a17dad34))
* **extractor:** chart-own the modality mapping ([#630](https://github.com/washu-tag/scout/issues/630)) ([ab1a535](https://github.com/washu-tag/scout/commit/ab1a5355487a04f3787f23ac96f1239487a24432))
* **hive:** Hive helm chart startup probe + other fixes ([#684](https://github.com/washu-tag/scout/issues/684)) ([7fbf936](https://github.com/washu-tag/scout/commit/7fbf9367830425d3aa5871234db3808db9283c67))
* **launchpad:** Customizable launchpad ([#636](https://github.com/washu-tag/scout/issues/636)) ([3ef7878](https://github.com/washu-tag/scout/commit/3ef7878b4c7fe826b563c686254fdaacb920f82b))
* pin temporal + open-webui image versions and haul them (supersedes [#631](https://github.com/washu-tag/scout/issues/631)) ([#637](https://github.com/washu-tag/scout/issues/637)) ([94a8f0c](https://github.com/washu-tag/scout/commit/94a8f0cb563d78e212ea8e2ef85f3af6ef2961be))
* pin temporal + open-webui versions exactly and haul their images ([94a8f0c](https://github.com/washu-tag/scout/commit/94a8f0cb563d78e212ea8e2ef85f3af6ef2961be))
* **report-viewer:** add a per-column profile row to the report-viewer search table ([#678](https://github.com/washu-tag/scout/issues/678)) ([e9b1394](https://github.com/washu-tag/scout/commit/e9b139474f0af25592cf19be4fd6e68d88084e47))


### Bug Fixes

* **chat:** tighten cohort rules in chat prompt and flag text matching in report viewer ([#685](https://github.com/washu-tag/scout/issues/685)) ([50b0291](https://github.com/washu-tag/scout/commit/50b0291d1c0431153c105e614af446b28152de01))
* **ci:** bootstrap seeds Scout images at build-lane tags, not :latest ([#662](https://github.com/washu-tag/scout/issues/662)) ([07d5659](https://github.com/washu-tag/scout/commit/07d565939f639a05fe70746dd46439e8fa74452d))
* **ci:** bootstrap-haul renders images-only (charts unpublished at first haul) ([#653](https://github.com/washu-tag/scout/issues/653)) ([4e6535f](https://github.com/washu-tag/scout/commit/4e6535f9b894f46764fa0b67464d1a826abcf28d))
* **ci:** fetch the OPA test binary from GitHub releases ([#644](https://github.com/washu-tag/scout/issues/644)) ([21686bf](https://github.com/washu-tag/scout/commit/21686bf484f4404073bfd97c013b40a3d2687f03))
* **ci:** reset main to dev versions and stop reset-dev consulting reset_exists ([#633](https://github.com/washu-tag/scout/issues/633)) ([f8f8e30](https://github.com/washu-tag/scout/commit/f8f8e30eb35562af4d8fff67afa264a2793be99c))
* **deploy:** flux Kustomization paths point at the artifact root ([#656](https://github.com/washu-tag/scout/issues/656)) ([c1b262f](https://github.com/washu-tag/scout/commit/c1b262f1d176994c91ef03e5cba7da9cbb864bbc))
* **deploy:** install Trino before the services that mount its cert ([#650](https://github.com/washu-tag/scout/issues/650)) ([9b3b475](https://github.com/washu-tag/scout/commit/9b3b47563ef702945510c36089e0cd448d75b683))
* **hl7-transformer:** Batch derivative table calculations ([#646](https://github.com/washu-tag/scout/issues/646)) ([11b3915](https://github.com/washu-tag/scout/commit/11b3915b0c879a86ddc8a8be6253555f81bef518))
* **hl7-transformer:** Revert hl7-transformer activity split [#495](https://github.com/washu-tag/scout/issues/495) and [#646](https://github.com/washu-tag/scout/issues/646) ([#657](https://github.com/washu-tag/scout/issues/657)) ([20170c5](https://github.com/washu-tag/scout/commit/20170c5349de25fac69b237f6c7a401550960b05))
* **ingest:** Better handling of spark connection errors in transformer ([#672](https://github.com/washu-tag/scout/issues/672)) ([8d1c32f](https://github.com/washu-tag/scout/commit/8d1c32fae5fb5202f4969b52a1ecb93781131993))
* **minio:** keep the Scout-only versioned flag out of the Tenant spec ([#649](https://github.com/washu-tag/scout/issues/649)) ([0d7ce84](https://github.com/washu-tag/scout/commit/0d7ce8450c04bd32331ce6a2cf1bab27aa69b6cb))
* **open-webui:** surface expired sessions, cap JWT to SSO lifetime ([#670](https://github.com/washu-tag/scout/issues/670)) ([caa7d54](https://github.com/washu-tag/scout/commit/caa7d54f6f6a978b1d20f5884d5cb698b482e2a4))
* **rads:** repair the RADS playbook query, fix period comparison, and align to cohort builder playbook patterns ([#668](https://github.com/washu-tag/scout/issues/668)) ([4738374](https://github.com/washu-tag/scout/commit/47383740fe5deb54147deab09978099716c9710e))
* **report-viewer:** force util-linux security upgrade in base image ([#661](https://github.com/washu-tag/scout/issues/661)) ([6055a24](https://github.com/washu-tag/scout/commit/6055a24cfb72be31b09b1a37e45742aacbe7d680))


### Performance Improvements

* **ingest:** Improve performance deriving patient mapping table ([#676](https://github.com/washu-tag/scout/issues/676)) ([6cf4cd4](https://github.com/washu-tag/scout/commit/6cf4cd46376c54805e0c0a4dd395459dbdd84e9c))
