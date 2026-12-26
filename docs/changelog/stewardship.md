# Stewardship changelog

<!-- pyml disable-num-lines 1000000 md012,md022,md024-->

Release Please writes this file in each release pull request
([Versioning and releases](../specs/intro/spec.md#versioning-and-releases));
do not edit it by hand.

## [1.58.0](https://github.com/epiphany40223/parishkit/compare/stewardship-v1.57.0...stewardship-v1.58.0) (2026-12-26)


### Features

* **stewardship:** let operator scripts use Docker through sudo ([b030436](https://github.com/epiphany40223/parishkit/commit/b030436971fbf61c6de913396c70de3ae9d0663c)), refs [#3951](https://github.com/epiphany40223/parishkit/issues/3951)
* **stewardship:** let the Family form hold own pages and parts ([73dfb04](https://github.com/epiphany40223/parishkit/commit/73dfb0463d6082285dce98bcaaa1650facb7b542))
* **stewardship:** name trying many again in the failed-send alert ([78122b1](https://github.com/epiphany40223/parishkit/commit/78122b198fa122db4a702f6faac09996946b6c2a)), refs [#3938](https://github.com/epiphany40223/parishkit/issues/3938)


### Bug Fixes

* **stewardship:** complete the restore tools and their runbook ([c0d9ada](https://github.com/epiphany40223/parishkit/commit/c0d9ada9d95491f626e7c80a95c4c1b3f23b52a7))
* **stewardship:** correct a wait and two scripts' exit status ([bf59780](https://github.com/epiphany40223/parishkit/commit/bf59780b1ce210560df9c5e6012add26a1a4f192))
* **stewardship:** do the restore's two clean-ups in pk-restore ([5b1675c](https://github.com/epiphany40223/parishkit/commit/5b1675c63730271f9bf3c6612443cb3b1e5e9515))
* **stewardship:** lead a restored site's review to its release ([c031fb0](https://github.com/epiphany40223/parishkit/commit/c031fb0cff51f5b29234edb0513ddb4ba72e2ff8))
* **stewardship:** let a dialog without an answer be closed ([d156aaf](https://github.com/epiphany40223/parishkit/commit/d156aafc89d7cb4d778c71374d767be01bec1dcf))
* **stewardship:** limit what a Family waits for on a busy site ([13c3a13](https://github.com/epiphany40223/parishkit/commit/13c3a13644a5687f60919bf3a70f5577726a0fad))
* **stewardship:** log a stop of Family email by a follow-up ([775235a](https://github.com/epiphany40223/parishkit/commit/775235a3b2f78e8248c3b3893a401a39552f1c98))
* **stewardship:** name a safe wait after closing the Family form ([adcc407](https://github.com/epiphany40223/parishkit/commit/adcc407da515d88fcb50d1fa706732fdbf455f72))
* **stewardship:** name the page when a restore gets no answer ([567008d](https://github.com/epiphany40223/parishkit/commit/567008d9e9a647599477b0b230d7ca5afe9b2cfc)), refs [#3850](https://github.com/epiphany40223/parishkit/issues/3850)
* **stewardship:** resume a restore that lost its config ([ee3ff76](https://github.com/epiphany40223/parishkit/commit/ee3ff76a0d782fbc67e55a9d12f57fdf6764ee43))
* **stewardship:** see a settings change that begins during a read ([eb750fa](https://github.com/epiphany40223/parishkit/commit/eb750faa92d147ccba9c5df95657dbcaad79e579))
* **stewardship:** show the way back from a destroyed database ([4c5a9fe](https://github.com/epiphany40223/parishkit/commit/4c5a9fe4af496b5df8e577bf0ec540e2cc7f7b10))
* **stewardship:** show unread logs as ? in the send monitor ([b750999](https://github.com/epiphany40223/parishkit/commit/b75099938607b77351bfe6c34e44901cc9d2943d)), refs [#3951](https://github.com/epiphany40223/parishkit/issues/3951)
* **stewardship:** start web while Valkey cannot be reached ([eb6ff1c](https://github.com/epiphany40223/parishkit/commit/eb6ff1c8f8ad36eb6ba65e05d1097b31b345822c))
* **stewardship:** stop waiting for a stopped key installer ([f9873e6](https://github.com/epiphany40223/parishkit/commit/f9873e6fc094d728250325aef754f8854b3cf581))
* **stewardship:** tell a failed operator query from a timeout ([e21a406](https://github.com/epiphany40223/parishkit/commit/e21a406465f3985472b4f1cf2928ad0274591d70))
* **stewardship:** tell a half-done set from an older one ([8601a8d](https://github.com/epiphany40223/parishkit/commit/8601a8d868dbfd2fa4e1536e1962fdc498993ffd))


### Performance Improvements

* **stewardship:** look Ministry contacts and counts up once ([12e397e](https://github.com/epiphany40223/parishkit/commit/12e397e459c8ee68a20cb8f7b3046b4b1dbef07a))

## [1.57.0](https://github.com/epiphany40223/parishkit/compare/stewardship-v1.56.0...stewardship-v1.57.0) (2026-12-26)


### Features

* **help:** draw short diagrams in help topics ([83b3087](https://github.com/epiphany40223/parishkit/commit/83b30872e260057751d599e59737b924d5adde20))
* **stewardship:** add help for the opening day of a campaign ([c3f83bd](https://github.com/epiphany40223/parishkit/commit/c3f83bd21778b7c8651045fe200765690db039db))
* **stewardship:** add the Finish the campaign page ([fa8b0bd](https://github.com/epiphany40223/parishkit/commit/fa8b0bd49bc25ec56270054e414b4246ace26348)), refs [#527](https://github.com/epiphany40223/parishkit/issues/527)
* **stewardship:** alert to mail that waits for a person ([a198454](https://github.com/epiphany40223/parishkit/commit/a198454ff47491f038f72f4682e471a3d8c7df19))
* **stewardship:** alert when the server's disk is low ([38cc97f](https://github.com/epiphany40223/parishkit/commit/38cc97fc885510f4c9bc13f9df3578ed41b77a27)), refs [#3768](https://github.com/epiphany40223/parishkit/issues/3768)
* **stewardship:** let a parish order the Family form's pages ([f7d7606](https://github.com/epiphany40223/parishkit/commit/f7d760659b8a8e8bd646d376d85aed6d9cd9b2fe)), refs [#1063](https://github.com/epiphany40223/parishkit/issues/1063)
* **stewardship:** let an Administrator choose the parish's colors ([6b9334d](https://github.com/epiphany40223/parishkit/commit/6b9334d86a36d4e10c393f94f7ffa0e865f80848))
* **stewardship:** let the Family form follow a page order ([fcd02cb](https://github.com/epiphany40223/parishkit/commit/fcd02cb7ac3c4ac85e11476dcd45893832cb3d5f))
* **stewardship:** say who loses Ministries when leader roles change ([65a4d9e](https://github.com/epiphany40223/parishkit/commit/65a4d9eac0b8003fde4d3ab80699d5dfdabb2837)), refs [#3801](https://github.com/epiphany40223/parishkit/issues/3801)
* **stewardship:** send a Family's invitation to the Testing recipient ([fa3a99a](https://github.com/epiphany40223/parishkit/commit/fa3a99a3a96e43d9c3e24c0a42d583138e8d6d58))
* **stewardship:** show how many people have each leader role ([da14284](https://github.com/epiphany40223/parishkit/commit/da142845e4a606e2622142c2d07a9b7f5b74658a))
* **stewardship:** show on Home what is left after a campaign ([f32f747](https://github.com/epiphany40223/parishkit/commit/f32f74722b294f8b91d905e7de1bb04211d08f3b)), refs [#527](https://github.com/epiphany40223/parishkit/issues/527)
* **stewardship:** try many failed emails again at once ([63dd5c4](https://github.com/epiphany40223/parishkit/commit/63dd5c484decb74ec5feb8c6574ce242f273eefe)), refs [#3916](https://github.com/epiphany40223/parishkit/issues/3916)
* **stewardship:** warn on Home when a campaign Ministry is gone ([74861d4](https://github.com/epiphany40223/parishkit/commit/74861d40766df78a975e206d915e896c0245d9e0)), refs [#3885](https://github.com/epiphany40223/parishkit/issues/3885)


### Bug Fixes

* **stewardship:** compare a gender as a word everywhere ([9cf1ba7](https://github.com/epiphany40223/parishkit/commit/9cf1ba79d0eb22d7c002985223be27441624b978)), refs [#3717](https://github.com/epiphany40223/parishkit/issues/3717)
* **stewardship:** compare a repeated decision with its first post ([c10ae0a](https://github.com/epiphany40223/parishkit/commit/c10ae0abee1b859d58b597d63ec707226ec22ce2)), refs [#3841](https://github.com/epiphany40223/parishkit/issues/3841)
* **stewardship:** correct the leader texts and help before a campaign ([9252680](https://github.com/epiphany40223/parishkit/commit/925268099a2aaf9d6af7fc046b1107ff49a05af8))
* **stewardship:** end a reminder send held behind a failed reminder ([ca9e281](https://github.com/epiphany40223/parishkit/commit/ca9e281ea8568bb6fe928d5a1228fca048013912)), refs [#3920](https://github.com/epiphany40223/parishkit/issues/3920)
* **stewardship:** find the invitation when its schedule was replaced ([501711d](https://github.com/epiphany40223/parishkit/commit/501711d6b5f010d08bd124faeb1f8c2b7cafd8c5))
* **stewardship:** fit most Admin pages at 200% text on a phone ([08ff8e6](https://github.com/epiphany40223/parishkit/commit/08ff8e6cd6f96282328b585c140a83f05d9cc22e)), refs [#3913](https://github.com/epiphany40223/parishkit/issues/3913)
* **stewardship:** fit the last Admin pages at 200% text on a phone ([a1faad5](https://github.com/epiphany40223/parishkit/commit/a1faad577342fffe8b5abe25ebd1c562aae68786)), refs [#3913](https://github.com/epiphany40223/parishkit/issues/3913)
* **stewardship:** inspection login in ops scripts, and a restore repair ([489b8c1](https://github.com/epiphany40223/parishkit/commit/489b8c1cfaefface816004fa55d1a4c1d4288f9f))
* **stewardship:** keep help pages in a phone's width at 200% text ([c6ebfaf](https://github.com/epiphany40223/parishkit/commit/c6ebfafa197796c38ef1991e47effa895dc7fb1b)), refs [#3899](https://github.com/epiphany40223/parishkit/issues/3899)
* **stewardship:** keep the mail alert open while mail is halted ([ebc0ba8](https://github.com/epiphany40223/parishkit/commit/ebc0ba80c29b93335a0da39225b1ec17cb63e5f6))
* **stewardship:** lead the mail alert to System health ([fa289a6](https://github.com/epiphany40223/parishkit/commit/fa289a6c5e8b7915a3a8a774860bd280841d36e3))
* **stewardship:** leave paused reports out of a mail resume ([6b82f5e](https://github.com/epiphany40223/parishkit/commit/6b82f5e166f064c9b73ab8b749ff2537b2d4041f)), refs [#3783](https://github.com/epiphany40223/parishkit/issues/3783)
* **stewardship:** offer Limitations in every campaign ([fdaafb6](https://github.com/epiphany40223/parishkit/commit/fdaafb62256f1209c78f2afdefad3632babf4634)), refs [#3895](https://github.com/epiphany40223/parishkit/issues/3895)
* **stewardship:** offer Stop this send when no email could be made ([f5acf2d](https://github.com/epiphany40223/parishkit/commit/f5acf2ddeb8b3f74d9f0915fc8ca71af4c1d2696))
* **stewardship:** read with the inspection login in two ops scripts ([82f43d3](https://github.com/epiphany40223/parishkit/commit/82f43d3b31e59fbeeb9c829e13eb04d0c3f811e4))
* **stewardship:** say what a waiting Family email waits for ([417bbe1](https://github.com/epiphany40223/parishkit/commit/417bbe12c4f07fdd133e7b8b49bf1f61946670cb))
* **stewardship:** say what is known when a request gets no answer ([6dcd636](https://github.com/epiphany40223/parishkit/commit/6dcd6363e246a157632429d14755bd435824c290))
* **stewardship:** say what's next in the setup wizard ([2e98614](https://github.com/epiphany40223/parishkit/commit/2e98614ef1652ff7d73a4cb23bba41977057abb4)), refs [#3806](https://github.com/epiphany40223/parishkit/issues/3806)
* **stewardship:** say when no leader is set or the campaign isn't open ([cf22d81](https://github.com/epiphany40223/parishkit/commit/cf22d81818f0e8052027fc744ee53470fee70db8)), refs [#3891](https://github.com/epiphany40223/parishkit/issues/3891)
* **stewardship:** say why removed Ministries weren't saved ([8bf4179](https://github.com/epiphany40223/parishkit/commit/8bf4179fba078e8ca68430f94fa844484d1908df)), refs [#3806](https://github.com/epiphany40223/parishkit/issues/3806)
* **stewardship:** send a report with charts and a very long list ([09b093e](https://github.com/epiphany40223/parishkit/commit/09b093e24f5807431ba0066788b0bafc7c0789f6))
* **stewardship:** show a failed send that a later one hides ([b6d78fa](https://github.com/epiphany40223/parishkit/commit/b6d78fa742b72f3151337d6f159037d963898718))
* **stewardship:** store single spaces in census values staff type ([5a32d92](https://github.com/epiphany40223/parishkit/commit/5a32d9230c60f3d5cfe48483f57069c4746eaa4a))
* **stewardship:** store single spaces in what a Family types ([43409dc](https://github.com/epiphany40223/parishkit/commit/43409dc47a6d13b116ddcfa0d6946cb2ad8fdbb1)), refs [#3717](https://github.com/epiphany40223/parishkit/issues/3717)
* **stewardship:** tidy two labels on the Admin Home page ([76c57a2](https://github.com/epiphany40223/parishkit/commit/76c57a2489157ae1c0f1d07b44cdd974a2fcfc62)), refs [#3885](https://github.com/epiphany40223/parishkit/issues/3885)


### Performance Improvements

* **stewardship:** count held reminders without joining all Families ([7e95467](https://github.com/epiphany40223/parishkit/commit/7e95467b5473e5ff8ff8b473662885e817727517)), refs [#3930](https://github.com/epiphany40223/parishkit/issues/3930)

## [1.56.0](https://github.com/epiphany40223/parishkit/compare/stewardship-v1.55.0...stewardship-v1.56.0) (2026-12-25)


### Features

* **stewardship:** ask before closing the Family portal ([ddd7219](https://github.com/epiphany40223/parishkit/commit/ddd72199e2096d73a575f9a40a7916c38f227596)), refs [#3788](https://github.com/epiphany40223/parishkit/issues/3788)
* **stewardship:** count Ministries with no leader on Home ([71b894b](https://github.com/epiphany40223/parishkit/commit/71b894bdffc6a0ca0a9e475dc0b249f262d22418)), refs [#3801](https://github.com/epiphany40223/parishkit/issues/3801)
* **stewardship:** end each alert with a link to its Admin page ([bf1675d](https://github.com/epiphany40223/parishkit/commit/bf1675dd8064d86686ba0ae2e5785e3d89187222))
* **stewardship:** enter contact changes by hand while updating is off ([62d99b8](https://github.com/epiphany40223/parishkit/commit/62d99b8f616e3dfddf160033e0b5af42cf18539d)), refs [#3713](https://github.com/epiphany40223/parishkit/issues/3713)
* **stewardship:** say on Home when a Ministry has no leader ([8358323](https://github.com/epiphany40223/parishkit/commit/835832335c23afc60dd3751d6f3eeae119734d37))
* **stewardship:** show free disk space, and link alerts to their page ([430fe39](https://github.com/epiphany40223/parishkit/commit/430fe39f7075dc8ec528b33e71fc362f297dd4e9))
* **stewardship:** show how long the Family form takes ([12b5cad](https://github.com/epiphany40223/parishkit/commit/12b5cadad26b8a3f1bd0e03cab23e702b15e9241)), refs [#3802](https://github.com/epiphany40223/parishkit/issues/3802)
* **stewardship:** show the Family form's speed, close small Admin gaps ([0f95699](https://github.com/epiphany40223/parishkit/commit/0f9569904c5f566e6f197aef493839374019ceeb))
* **stewardship:** show the server's free disk space ([5abc700](https://github.com/epiphany40223/parishkit/commit/5abc70093529a2cb65350ec83e53bb293fd91cac)), refs [#3768](https://github.com/epiphany40223/parishkit/issues/3768)
* **stewardship:** tell an outside monitor when services stop ([e37cc86](https://github.com/epiphany40223/parishkit/commit/e37cc86229ded49c1f8769d7f7ee586e1f31428d)), refs [#3764](https://github.com/epiphany40223/parishkit/issues/3764)


### Bug Fixes

* **stewardship:** answer the first Administrator during setup ([0ca6e69](https://github.com/epiphany40223/parishkit/commit/0ca6e696a0a8ec61ee3ea09b4e9ffb435865a833))
* **stewardship:** ask before the setup wizard discards typing ([3dbbaa7](https://github.com/epiphany40223/parishkit/commit/3dbbaa7f8ca818a6f505d783413034f52fcf9627)), refs [#3782](https://github.com/epiphany40223/parishkit/issues/3782)
* **stewardship:** check first in the local test site's tool ([bb6143b](https://github.com/epiphany40223/parishkit/commit/bb6143bf941b6524bc93e2cc64a8e96d4e880991)), refs [#3757](https://github.com/epiphany40223/parishkit/issues/3757)
* **stewardship:** correct words about Ministries and refused email ([0f67d2a](https://github.com/epiphany40223/parishkit/commit/0f67d2aec568ea28532b95adc1a6da2254480120))
* **stewardship:** decide with the current stage and the same facts ([5b1740b](https://github.com/epiphany40223/parishkit/commit/5b1740bc7e8ef47bebbf104cbca32940882d6a63))
* **stewardship:** end a Family sign-in when the browser closes ([df2914a](https://github.com/epiphany40223/parishkit/commit/df2914a293662d02db24799f6082c56f8b44ed73))
* **stewardship:** explain what Campaign comparison leaves out ([333cb83](https://github.com/epiphany40223/parishkit/commit/333cb839fa4e5d61378c2fff6d9cbe43edb3e668))
* **stewardship:** give an email sent again its full number of tries ([73b9e64](https://github.com/epiphany40223/parishkit/commit/73b9e64e0cc65745f045c48542c2f2aa6a4abf79))
* **stewardship:** give every toned notice its icon and level ([f6ab83e](https://github.com/epiphany40223/parishkit/commit/f6ab83eb3424c65cffd294bb69dbd1b183ae435a))
* **stewardship:** guide a first setup, and match specs and help ([d306ef2](https://github.com/epiphany40223/parishkit/commit/d306ef2432fbd31d0968c73bf225ffcd2a0d4af4))
* **stewardship:** keep a mark that a stale undo would remove ([7c957d8](https://github.com/epiphany40223/parishkit/commit/7c957d8bfb717c6292cc6d9cc2a724004153a4ee)), refs [#3752](https://github.com/epiphany40223/parishkit/issues/3752)
* **stewardship:** keep a right gender entry from showing as withdrawn ([0ff0376](https://github.com/epiphany40223/parishkit/commit/0ff037637b0ae99304a0a1c443a6b9d81c9cb4d3))
* **stewardship:** keep an open Review one at a time page current ([e2a6d3a](https://github.com/epiphany40223/parishkit/commit/e2a6d3a29ca2829dcb26ce3b388670b88e5f6ca2)), refs [#3803](https://github.com/epiphany40223/parishkit/issues/3803)
* **stewardship:** keep the file field in view after an upload ([676bc1b](https://github.com/epiphany40223/parishkit/commit/676bc1b2b74e2378e062c5047d79df69d9485b1b))
* **stewardship:** keep the review lists still as rows are ticked ([af8b3f6](https://github.com/epiphany40223/parishkit/commit/af8b3f6e72eef9b29a38e825dcd99f6afa5adc2e)), refs [#3759](https://github.com/epiphany40223/parishkit/issues/3759)
* **stewardship:** leave the focus alone after Stay ([b021bae](https://github.com/epiphany40223/parishkit/commit/b021baef98933b96e4638f39424f14d284222ddd)), refs [#3782](https://github.com/epiphany40223/parishkit/issues/3782)
* **stewardship:** let an update run its own image clean-up ([12c505d](https://github.com/epiphany40223/parishkit/commit/12c505d3c43a3060046dfc499fd4b3e543a637c3))
* **stewardship:** let pk-admin help print the help centre's topics ([83a848d](https://github.com/epiphany40223/parishkit/commit/83a848d0ec2d52a8771a0a267136a97d869f0892)), refs [#3805](https://github.com/epiphany40223/parishkit/issues/3805)
* **stewardship:** let the scheduler wait quietly for a new site's setup ([86abb3d](https://github.com/epiphany40223/parishkit/commit/86abb3dba14ee5e897efae2bb7d126beebc094fe))
* **stewardship:** make the updater's ways back clear and safe ([bdce41d](https://github.com/epiphany40223/parishkit/commit/bdce41de80fc6b8930f58352b4d6e146cec38e4b))
* **stewardship:** never start services after a cut resume ([39824f4](https://github.com/epiphany40223/parishkit/commit/39824f4f9ec756069f7a5b9e7183f7c27ade4ac0))
* **stewardship:** raise no failure alert for a deliberate rollback ([00e6212](https://github.com/epiphany40223/parishkit/commit/00e62128cb917747061d5b1ff87c345a8a026ff7))
* **stewardship:** recover a key whose save stopped half way ([279df30](https://github.com/epiphany40223/parishkit/commit/279df30f15f364737c4c7f650bf78a8e16163b94))
* **stewardship:** recover a Staff user who may see Family pledges ([3201469](https://github.com/epiphany40223/parishkit/commit/3201469d2f9fbb9622d7320f3c8811b403aaa1a9)), refs [#3720](https://github.com/epiphany40223/parishkit/issues/3720)
* **stewardship:** refuse a parameter that a page ignores in pk-admin ([e4f0c0a](https://github.com/epiphany40223/parishkit/commit/e4f0c0a782b9214874fb446bd8698096ae174e8b)), refs [#3805](https://github.com/epiphany40223/parishkit/issues/3805)
* **stewardship:** refuse unknown names and print help in pk-admin ([e52ffe2](https://github.com/epiphany40223/parishkit/commit/e52ffe28fa1a69b5d7b0b0537eab149fafc4e936))
* **stewardship:** restart a backup whose files change under it ([d30bcc2](https://github.com/epiphany40223/parishkit/commit/d30bcc2e564a6bec15651ba6066bd4898ffc973e)), refs [#3805](https://github.com/epiphany40223/parishkit/issues/3805)
* **stewardship:** say a gone Ministry's leaders lose its requests ([fc99fe7](https://github.com/epiphany40223/parishkit/commit/fc99fe7450d675050997e20f5e08a200eb0ad98a)), refs [#3801](https://github.com/epiphany40223/parishkit/issues/3801)
* **stewardship:** say each Family step's place and state in its name ([15e7700](https://github.com/epiphany40223/parishkit/commit/15e7700863bfb051150cd4dfd6146162c5efcb60))
* **stewardship:** say how to start services after an update's backup ([7bf8f8e](https://github.com/epiphany40223/parishkit/commit/7bf8f8eae0de78334dfeb01c6daad2c506e3198a))
* **stewardship:** say in the help that a new campaign's load starts ([42fdf95](https://github.com/epiphany40223/parishkit/commit/42fdf952a4c88ec4abd4f84caa4e2dcf18eb65c7))
* **stewardship:** say refreshes are held while the site goes live ([b147617](https://github.com/epiphany40223/parishkit/commit/b147617ba33b0dd44366f69af61b15ff62ba1c61))
* **stewardship:** say that a person a Family added is on the way ([8fd44dc](https://github.com/epiphany40223/parishkit/commit/8fd44dceb6c557b7ce7537bc946b7a2ab8904a6d))
* **stewardship:** say what Data to fix counts and what refreshes do ([865f841](https://github.com/epiphany40223/parishkit/commit/865f841d23b7effe03654c7c4232145c937d9538))
* **stewardship:** say what to do on System health, and keep a Ministry ([160d2f5](https://github.com/epiphany40223/parishkit/commit/160d2f57f87be7b28f8bfe392f7646ffd9dd8c9e))
* **stewardship:** say when a setup save's result is unknown ([c5050ea](https://github.com/epiphany40223/parishkit/commit/c5050ea5ba34975d4b9925e41963e3f04c8bb6b1)), refs [#3782](https://github.com/epiphany40223/parishkit/issues/3782)
* **stewardship:** say when an imported year is not compared ([7ea5f56](https://github.com/epiphany40223/parishkit/commit/7ea5f565e98a775527581bc25545401db332d82a)), refs [#3804](https://github.com/epiphany40223/parishkit/issues/3804)
* **stewardship:** say why a right Family code is refused ([5f880fe](https://github.com/epiphany40223/parishkit/commit/5f880fe6f64059d1b76f9b0b8bb2bef194c9a7f5))
* **stewardship:** say why the comparison table shows a dash ([576519e](https://github.com/epiphany40223/parishkit/commit/576519e17eabc8ae410658cf3ae99b7d3d21de95)), refs [#3804](https://github.com/epiphany40223/parishkit/issues/3804)
* **stewardship:** show a change's facts on the response hub ([b58e130](https://github.com/epiphany40223/parishkit/commit/b58e1303776c41d1816f4157f8110105c2fdb264)), refs [#3751](https://github.com/epiphany40223/parishkit/issues/3751)
* **stewardship:** show a gender ParishSoft holds without a mark ([eda44c3](https://github.com/epiphany40223/parishkit/commit/eda44c32557f1c00289804b15e7fb575bfc1ac79))
* **stewardship:** show pk-admin help pages to a read-only session ([e3d478a](https://github.com/epiphany40223/parishkit/commit/e3d478ab307161f4a00a266112fa19cdc7d98b44))
* **stewardship:** show refusal levels in the campaign wizard ([8731466](https://github.com/epiphany40223/parishkit/commit/87314665ff971614951695faf657ec59247e7f9a)), refs [#3806](https://github.com/epiphany40223/parishkit/issues/3806)
* **stewardship:** show that a decision was not recorded ([8692a92](https://github.com/epiphany40223/parishkit/commit/8692a92f528283a15f73fd713ffc1ede88a27ec4)), refs [#3756](https://github.com/epiphany40223/parishkit/issues/3756)
* **stewardship:** show that a Submit is working, and end a hung one ([5b630e8](https://github.com/epiphany40223/parishkit/commit/5b630e80487f1d846a9ae0fe16b9489338bae529))
* **stewardship:** show when preparing go-live mail runs or fails ([021d6da](https://github.com/epiphany40223/parishkit/commit/021d6daabf17e564488a00f38f25a5b4e2502ca9))
* **stewardship:** stop promising the comparison PDF's charts on one page ([7541950](https://github.com/epiphany40223/parishkit/commit/754195026f1b2e62b8d3c929616bd8a7d5ecf2e9)), refs [#3804](https://github.com/epiphany40223/parishkit/issues/3804)
* **stewardship:** tell a Family its link works again in seconds ([9d6718b](https://github.com/epiphany40223/parishkit/commit/9d6718bb721a7688a98426aba39c4c707a021425))
* **stewardship:** tell a Family that the campaign closed ([cf3e5fb](https://github.com/epiphany40223/parishkit/commit/cf3e5fbc28e9c53e9dbe2316b8981fa672d987ae))
* **stewardship:** tell Families what was not submitted ([d1b91cb](https://github.com/epiphany40223/parishkit/commit/d1b91cba6731c373dbf90c9b495f34d6fd50f65c))
* **stewardship:** tell pk-admin why a decision was not recorded ([705d069](https://github.com/epiphany40223/parishkit/commit/705d0693e9619edf3604d1ae2be752c2db44122e)), refs [#3836](https://github.com/epiphany40223/parishkit/issues/3836)
* **stewardship:** wait for the check when the same key is saved ([6f0485e](https://github.com/epiphany40223/parishkit/commit/6f0485e47d099bd64e72ecd91180dfadf1a9fee2))
* **stewardship:** warn a Family that leaves without submitting ([0282cb7](https://github.com/epiphany40223/parishkit/commit/0282cb7c22f764cdc9721154cca03d5c78ff096a))
* **stewardship:** warn when a user change gives wide access ([83edc07](https://github.com/epiphany40223/parishkit/commit/83edc07d16e425e309ed51f1aea684ad47f495cd)), refs [#3806](https://github.com/epiphany40223/parishkit/issues/3806)
* **stewardship:** withdraw an edited pause or resume preview ([ae5da15](https://github.com/epiphany40223/parishkit/commit/ae5da151418a5a38347d061f9a95548abc177aac)), refs [#3782](https://github.com/epiphany40223/parishkit/issues/3782)

## [1.55.0](https://github.com/epiphany40223/parishkit/compare/stewardship-v1.54.0...stewardship-v1.55.0) (2026-12-24)


### Features

* **stewardship:** remind to delete test emails with real codes ([b6a34c5](https://github.com/epiphany40223/parishkit/commit/b6a34c581d4aa6174f9cefbc1750cfbac8abb319))


### Bug Fixes

* **stewardship:** correct closing help and match specs to the code ([4c5f991](https://github.com/epiphany40223/parishkit/commit/4c5f991df4772bc95e482c35c8460f6b51bc4a79))
* **stewardship:** halt a send whose emails keep being refused ([ce03acb](https://github.com/epiphany40223/parishkit/commit/ce03acb2d23e8edf3ad7b3876b584101b94e3a5a))
* **stewardship:** keep good addresses when mail is refused by policy ([4cf6c11](https://github.com/epiphany40223/parishkit/commit/4cf6c11f9a7eaff5fae333072ef1f791e5b6ebf2))
* **stewardship:** keep statistics on after a refused outcome ([8128014](https://github.com/epiphany40223/parishkit/commit/81280146be2be0b8385ffd808226282db7475672))
* **stewardship:** let refreshes run past emails that failed ([3cffef1](https://github.com/epiphany40223/parishkit/commit/3cffef171f4774dbcf961ed14f5e025aae42df36))
* **stewardship:** make pk-admin ask for --yes before risky forms ([750e728](https://github.com/epiphany40223/parishkit/commit/750e728e81f972dab310d73ad3103d9eb0fd206a)), refs [#3762](https://github.com/epiphany40223/parishkit/issues/3762)
* **stewardship:** make pk-admin ask for --yes to apply and send ([9ba6e61](https://github.com/epiphany40223/parishkit/commit/9ba6e61ee680b2eabb1fe613e3f9cde9602709ab)), refs [#3772](https://github.com/epiphany40223/parishkit/issues/3772)
* **stewardship:** make pk-admin's answers match what happened ([a583926](https://github.com/epiphany40223/parishkit/commit/a583926de70c618ea93f645fd4cf9a40818b1a4b)), refs [#3754](https://github.com/epiphany40223/parishkit/issues/3754)
* **stewardship:** name a Ministry choice that a role setting drops ([278a115](https://github.com/epiphany40223/parishkit/commit/278a115ee536e09c8f0168b9e147b7e7b44d7d1b))
* **stewardship:** refuse to stop a send while go-live prepares mail ([874202f](https://github.com/epiphany40223/parishkit/commit/874202f2b9c23f0aa7ffb2e0429bde5aaf0f137f))
* **stewardship:** say in the log what happened to go-live ([ed76264](https://github.com/epiphany40223/parishkit/commit/ed76264cf191b0e47235e5fc3a2cc0a4e923b652))
* **stewardship:** say what holds after a campaign closes ([22d22ea](https://github.com/epiphany40223/parishkit/commit/22d22ea0cb53e21f69b9575c9d9aa353ebb17f09)), refs [#527](https://github.com/epiphany40223/parishkit/issues/527)
* **stewardship:** say when a change sends email; keep a pause a pause ([555f571](https://github.com/epiphany40223/parishkit/commit/555f571790a97014e29ecc70f936d18b128d8888))
* **stewardship:** say when a new text or date sends email at once ([1b61df9](https://github.com/epiphany40223/parishkit/commit/1b61df9a00b21f1d1ca8d887cf1c8e516c58bf93)), refs [#3776](https://github.com/epiphany40223/parishkit/issues/3776)
* **stewardship:** say when an email whose time has passed goes out ([09372b2](https://github.com/epiphany40223/parishkit/commit/09372b2a4443300edcb9150024b000698386a239))
* **stewardship:** say when no address of a Family has an email ([f3b029a](https://github.com/epiphany40223/parishkit/commit/f3b029a19ead8ca9e570b749dfe6f0237a7fefec))
* **stewardship:** send nothing of a report email while it is paused ([f2c837c](https://github.com/epiphany40223/parishkit/commit/f2c837cd43735eff0edf40d3c37a3a307eada086)), refs [#3779](https://github.com/epiphany40223/parishkit/issues/3779)
* **stewardship:** send reports that only compare past campaigns ([6d24a3d](https://github.com/epiphany40223/parishkit/commit/6d24a3d8b0cb7a5d43296ed7d7e4722f49bb65b9))
* **stewardship:** show an email that failed before sending as Failed ([ffc2d42](https://github.com/epiphany40223/parishkit/commit/ffc2d42be147e5e6e8b2e301a69c627a5d6e14a6))
* **stewardship:** show failed emails and stopped sends as such ([484c488](https://github.com/epiphany40223/parishkit/commit/484c48857f17d44eb22ad929b41e25e2d675a2fb))
* **stewardship:** show how to check entries no refresh checks ([19a1be3](https://github.com/epiphany40223/parishkit/commit/19a1be3606625a885ad27c49fc5b2df506e9783b))
* **stewardship:** stop misjudging typed genders and emails ([f46723f](https://github.com/epiphany40223/parishkit/commit/f46723fe7b02b66b05ddcc544d931bf5c480433e))

## [1.54.0](https://github.com/epiphany40223/parishkit/compare/stewardship-v1.53.1...stewardship-v1.54.0) (2026-12-22)


### Features

* **stewardship:** warn when a recorded site fails over HTTPS ([7ca09fa](https://github.com/epiphany40223/parishkit/commit/7ca09fa09935701eafd61d1089ea7ea501060e0c)), refs [#3661](https://github.com/epiphany40223/parishkit/issues/3661)


### Bug Fixes

* **security:** move Valkey to a build with Debian's fixes ([5749786](https://github.com/epiphany40223/parishkit/commit/57497866b7a7a1729ddb68f7f9a8e4c4923e3103)), refs [#2950](https://github.com/epiphany40223/parishkit/issues/2950)
* **stewardship:** finish a provisioning stopped at its last file ([346affd](https://github.com/epiphany40223/parishkit/commit/346affd5556f74996a138f9f31f6f8d9059a80f4))
* **stewardship:** let database-roles run again on a real site ([3105133](https://github.com/epiphany40223/parishkit/commit/3105133bc581b8ea5a22caa4520fa8645e3062db)), refs [#3682](https://github.com/epiphany40223/parishkit/issues/3682)
* **stewardship:** pass an update while the Family portal is closed ([6546b4e](https://github.com/epiphany40223/parishkit/commit/6546b4e2c69eac239c53db3d8e942fdfeba869dc)), refs [#3660](https://github.com/epiphany40223/parishkit/issues/3660)
* **stewardship:** say when an update leaves the scheduler stopped ([8140739](https://github.com/epiphany40223/parishkit/commit/8140739e184c57b3f6d842d1fb38f2aac1b57fdd))

## [1.53.1](https://github.com/epiphany40223/parishkit/compare/stewardship-v1.53.0...stewardship-v1.53.1) (2026-12-22)


### Bug Fixes

* **stewardship:** draw Show all 24 px high ([2c7b380](https://github.com/epiphany40223/parishkit/commit/2c7b3807e2c2e1f836b87183505c689535d28ca1))
* **stewardship:** draw the settled form looks once, in the shared sheet ([cd7b77b](https://github.com/epiphany40223/parishkit/commit/cd7b77bf25a00c052305b53e8b0a4a45c229745d)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** draw tiles, cards and disclosures in one sheet ([2a7ff00](https://github.com/epiphany40223/parishkit/commit/2a7ff0006fd02b674db7d1733f2fde757f509728))
* **stewardship:** drop the response recap from the Thank You page ([63b851d](https://github.com/epiphany40223/parishkit/commit/63b851dcfd4f74fffda7de5296a5e7ca8b17697e)), refs [#3627](https://github.com/epiphany40223/parishkit/issues/3627)
* **stewardship:** keep a form's date box inside a phone's form ([f0cbced](https://github.com/epiphany40223/parishkit/commit/f0cbcedfc32bab9ff82488edd158a45a630af14e)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** keep backups out of an upgrade's offline step ([056ae19](https://github.com/epiphany40223/parishkit/commit/056ae19975c38cec8b509633f806b52766a9144b)), refs [#3622](https://github.com/epiphany40223/parishkit/issues/3622)
* **stewardship:** keep follow-up's short fields inside a phone's form ([178a138](https://github.com/epiphany40223/parishkit/commit/178a138468acce5133126be4d9ff09ab4e3ce963)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** keep the refresh rows' times inside a phone's row ([a51c675](https://github.com/epiphany40223/parishkit/commit/a51c6752a34def8254ccbb0fa9d49ba84335001b)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** make Data notes 14 px and pin the review count ([1a2b7e1](https://github.com/epiphany40223/parishkit/commit/1a2b7e18983409f88bc8a70feb0201b38623c4fc)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** make follow-up's contact date and time 15rem ([28ba6de](https://github.com/epiphany40223/parishkit/commit/28ba6de3e510f61190a2f0759780ffa279649a1a)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** prefer GNU's timeout for the host scripts' limits ([8f5a756](https://github.com/epiphany40223/parishkit/commit/8f5a75697c1474ff0e00f081a20c235edcf1f70b))
* **stewardship:** say plainly why a stale Submit was not saved ([cb201b5](https://github.com/epiphany40223/parishkit/commit/cb201b584fa5d2cc81ce50a5c7331c7ae2c81cf6))
* **stewardship:** say what a pair's container asks of its page ([4fb6f16](https://github.com/epiphany40223/parishkit/commit/4fb6f160847012a00252c46c2b400069ed6a4792)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** settle step 7's five shared looks ([ce41d64](https://github.com/epiphany40223/parishkit/commit/ce41d64863c07b206cc70cd5e455f66957cf5515)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** share the last disclosures and form page spacing ([67b316f](https://github.com/epiphany40223/parishkit/commit/67b316f93a2873b30269141a4fa86c672b0cdbbf))
* **stewardship:** stand every choice group's legend 4 px over it ([91d14ae](https://github.com/epiphany40223/parishkit/commit/91d14ae046d3e4eb53ea3b1fd3b15a29f828cc61)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)

## [1.53.0](https://github.com/epiphany40223/parishkit/compare/stewardship-v1.52.0...stewardship-v1.53.0) (2026-12-21)


### Features

* **stewardship:** accept a Submit from an out-of-date Family form ([4a7dcb4](https://github.com/epiphany40223/parishkit/commit/4a7dcb4f3189f62f2fb05a41e4b39608b7c30579))
* **stewardship:** add a command that compares a database's schema ([ebe32b1](https://github.com/epiphany40223/parishkit/commit/ebe32b18a5fc22eb6c6ee81dbb9fe855556260cc))
* **stewardship:** add a command that compares a database's schema ([38ee504](https://github.com/epiphany40223/parishkit/commit/38ee5043f6f2f60e18f377467048201f44a69544)), refs [#3467](https://github.com/epiphany40223/parishkit/issues/3467)
* **stewardship:** add the Memberships to renew report ([34a5c60](https://github.com/epiphany40223/parishkit/commit/34a5c604b1587a92445f6c45bac731561ef6a190))
* **stewardship:** add the Memberships to renew report ([67120c9](https://github.com/epiphany40223/parishkit/commit/67120c914c00875e72eb1c565c0fee6362d67d46)), refs [#3361](https://github.com/epiphany40223/parishkit/issues/3361)
* **stewardship:** alert when updates fail or stop ([3a0e1b8](https://github.com/epiphany40223/parishkit/commit/3a0e1b8f17bd6eecf2b510f289c89a2b57999972))
* **stewardship:** alert when updates fail or stop ([619ec08](https://github.com/epiphany40223/parishkit/commit/619ec082f8da234e9d818075480c8b79c69fce45)), refs [#3553](https://github.com/epiphany40223/parishkit/issues/3553)
* **stewardship:** check Docker Compose before an upgrade stops ([6899863](https://github.com/epiphany40223/parishkit/commit/689986338fda176a5805d3d7e62a4209c42191a1))
* **stewardship:** check Docker Compose before an upgrade stops ([2dcd945](https://github.com/epiphany40223/parishkit/commit/2dcd94566d28868ac7f9ca1e2fe495f66abd9429)), refs [#3572](https://github.com/epiphany40223/parishkit/issues/3572)
* **stewardship:** count stale updates from the last good check ([7c9ec41](https://github.com/epiphany40223/parishkit/commit/7c9ec4194fe220ded6528ab6b67ee3fdaa8c89c8)), refs [#3553](https://github.com/epiphany40223/parishkit/issues/3553)
* **stewardship:** give Integrations a status column ([99c0787](https://github.com/epiphany40223/parishkit/commit/99c0787dd91ef56542643aeb4b164634418e675c))
* **stewardship:** keep the household card's answer like a Member's ([d72ba8a](https://github.com/epiphany40223/parishkit/commit/d72ba8ad30c170b5ef87cc5d46dee9653aaec8c3))
* **stewardship:** list a failed Slack alert on System health ([9780027](https://github.com/epiphany40223/parishkit/commit/97800274ed6431fc875004252109556a27cc303d))
* **stewardship:** list a failed Slack alert on System health ([9787138](https://github.com/epiphany40223/parishkit/commit/9787138dd3218be7bbcf5246a86308da19ca2fb3)), refs [#3457](https://github.com/epiphany40223/parishkit/issues/3457)
* **stewardship:** open the household's card on its earlier answer ([30f4ec7](https://github.com/epiphany40223/parishkit/commit/30f4ec75d9a7fefa71c874db79ea79466a84b6ae))
* **stewardship:** put cannot participate in the Ministry card ([7da217c](https://github.com/epiphany40223/parishkit/commit/7da217ce6b8e9640bff90c23f2ae12a111faea3e))
* **stewardship:** put cannot participate in the Ministry card ([af9a1f7](https://github.com/epiphany40223/parishkit/commit/af9a1f7b9cbe1783f8e8207c67fc34bff356c8fa))
* **stewardship:** run the upgrade's host half under the updater ([644d5e8](https://github.com/epiphany40223/parishkit/commit/644d5e8fb1c8567557dcf38f8b1ea57321a09be7))
* **stewardship:** run the upgrade's host half under the updater ([cfd495a](https://github.com/epiphany40223/parishkit/commit/cfd495a6c97122ec95a9dde3221da34dcdefe1c4)), refs [#3468](https://github.com/epiphany40223/parishkit/issues/3468)
* **stewardship:** shorten the Admin notices on a phone ([c1fb199](https://github.com/epiphany40223/parishkit/commit/c1fb199d2c298e4949146147cf1bc567a048c94f))
* **stewardship:** shorten the Admin notices on a phone ([5cc0841](https://github.com/epiphany40223/parishkit/commit/5cc084117391e7880abc1c4b5ba2c0cf7abfacd1)), refs [#3426](https://github.com/epiphany40223/parishkit/issues/3426)
* **stewardship:** show report email states as badges ([f8843bc](https://github.com/epiphany40223/parishkit/commit/f8843bc131c6676a9e0003606f7f7c7ac0e59e51))
* **stewardship:** show states as badges with a word, icon and colour ([c011a22](https://github.com/epiphany40223/parishkit/commit/c011a22c9afcea18029c694ddb69b8434e93048a))
* **stewardship:** show the installed version and updates on Home ([0141aa2](https://github.com/epiphany40223/parishkit/commit/0141aa281f76abdce52b34ef1712003ab9f3aeaa))
* **stewardship:** show the installed version and updates on Home ([d4f4bc0](https://github.com/epiphany40223/parishkit/commit/d4f4bc06de71a5c7079375297e369d03227f4355)), refs [#3553](https://github.com/epiphany40223/parishkit/issues/3553)
* **stewardship:** show what the last Family Submit stored ([0c85312](https://github.com/epiphany40223/parishkit/commit/0c85312beb415aa0dd138738af0634ee313770d4))
* **stewardship:** store how the household's card was answered ([d62018e](https://github.com/epiphany40223/parishkit/commit/d62018e7f7a723c9ab3c50c16ca2e577d3346b5c))
* **stewardship:** the last page a Family submits wins ([9c0a56d](https://github.com/epiphany40223/parishkit/commit/9c0a56d362c81e1c813f7e5c1556dde3a564c109))


### Bug Fixes

* **help:** draw the Ask IT callout as a notice, not a side bar ([4eed24f](https://github.com/epiphany40223/parishkit/commit/4eed24f3188d7870c0ae089ab0fb97e6719a3701))
* **release:** log each hang the evidence lookup recovers from ([a685914](https://github.com/epiphany40223/parishkit/commit/a6859143de86db589fc51a2b2b0d9abefceaa3f2))
* **release:** log each hang the evidence lookup recovers from ([938995c](https://github.com/epiphany40223/parishkit/commit/938995c210e7c2bbceeb1f6c10f8676961b49d9d))
* **security:** move PostgreSQL to a build with Debian's passwd fix ([69c50ce](https://github.com/epiphany40223/parishkit/commit/69c50ce67d3962aa9b20de833fd8b11adc873595))
* **security:** move PostgreSQL to a build with Debian's passwd fix ([98eb05e](https://github.com/epiphany40223/parishkit/commit/98eb05ec6345221fbd9357392bb834f7e2dabcb8)), refs [#2950](https://github.com/epiphany40223/parishkit/issues/2950)
* **stewardship:** accept a Submit from an older tab of the session ([2b61856](https://github.com/epiphany40223/parishkit/commit/2b618569c3ddf9cdbbd7eb589b09fd6a5f78777e))
* **stewardship:** accept a Submit when a new Member has no name ([099961a](https://github.com/epiphany40223/parishkit/commit/099961aca83538acc0d1b8d60255fc29ced1e52f))
* **stewardship:** accept a Submit when a new Member has no name ([695d96a](https://github.com/epiphany40223/parishkit/commit/695d96ad69c60f7fac92491aad56cf93b90eb169)), refs [#3472](https://github.com/epiphany40223/parishkit/issues/3472)
* **stewardship:** accept a Submit when a way to give now needs a note ([cf975ea](https://github.com/epiphany40223/parishkit/commit/cf975ea4dd8bbb3e07bfb82106387293598aed78))
* **stewardship:** accept a Submit when a way to give now needs a note ([24a5aeb](https://github.com/epiphany40223/parishkit/commit/24a5aeb145e48dceb332afd223e8375346bff7d4))
* **stewardship:** answer a refused form with a page, not plain text ([3da3d64](https://github.com/epiphany40223/parishkit/commit/3da3d64e9ddf49a317984159d905d9f742a063d6))
* **stewardship:** break a long email in Review one at a time ([37213f6](https://github.com/epiphany40223/parishkit/commit/37213f6efabaf66de4ec4bb51dc054f46c8c7d6a))
* **stewardship:** draw an empty campaign image slot on one line ([33eed3f](https://github.com/epiphany40223/parishkit/commit/33eed3f3dfa4462be2f54af874bdf8cb51e2451f))
* **stewardship:** draw every "i" button in the family look ([d680506](https://github.com/epiphany40223/parishkit/commit/d680506659a0a0d477042a8f4de9c3cddd479277)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** draw every Admin money field one way ([c4c2690](https://github.com/epiphany40223/parishkit/commit/c4c2690ce96c518a3577c7f0f7556e1741e02f40)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** draw every plain badge in one colour ([1073f1a](https://github.com/epiphany40223/parishkit/commit/1073f1aedd86bf9b2f20284fd4e38b92bd27aab6)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** draw the ends-Testing caution on Go live ([a34ddbe](https://github.com/epiphany40223/parishkit/commit/a34ddbe6b4ad0e15400757d910422d378286af83))
* **stewardship:** draw the small shared Admin parts one way ([eedacb0](https://github.com/epiphany40223/parishkit/commit/eedacb0a7d9f2ae4b45a1bf4d0a3f6600de0c565))
* **stewardship:** explain a failed setup step below its boxes ([50c0f56](https://github.com/epiphany40223/parishkit/commit/50c0f56d51e16ba6eb9042d171dd7ca4079d339b))
* **stewardship:** explain a failed setup step below its boxes ([e730a74](https://github.com/epiphany40223/parishkit/commit/e730a7420bf56fc9b9d08b8bb5c4088fc9ab0145))
* **stewardship:** fail an upgrade whose checks could not look ([cc618a6](https://github.com/epiphany40223/parishkit/commit/cc618a69c8a399603fd7917f2f4f71b91a4ee337))
* **stewardship:** fail an upgrade whose checks could not look ([6c3005a](https://github.com/epiphany40223/parishkit/commit/6c3005aa9924cbdfe001c7937205fedbb3341ddf)), refs [#3494](https://github.com/epiphany40223/parishkit/issues/3494)
* **stewardship:** fit the Family form on narrow screens and large text ([c81e25a](https://github.com/epiphany40223/parishkit/commit/c81e25a84668da49f0fe83c3321547bb5c82d02c))
* **stewardship:** fix four faults of an upgrade that fails by hand ([65f6599](https://github.com/epiphany40223/parishkit/commit/65f65996f8cdafbc1455595472ad3e84f09970a0))
* **stewardship:** fix four faults of an upgrade that fails by hand ([d113fb2](https://github.com/epiphany40223/parishkit/commit/d113fb22d6059f430d84731e3975421fa5f8efc0)), refs [#3492](https://github.com/epiphany40223/parishkit/issues/3492)
* **stewardship:** give Admin error pages one main way on ([6c02efe](https://github.com/epiphany40223/parishkit/commit/6c02efe26633f2777a69e9ecf0ea65a3c8bf69be))
* **stewardship:** give each "i" on the Family form a 44 px target ([14795bd](https://github.com/epiphany40223/parishkit/commit/14795bdb1260dda842f71150e4aa24f3d09448ee))
* **stewardship:** keep a card's second link inside it on a phone ([9c65190](https://github.com/epiphany40223/parishkit/commit/9c651903798919c6ceb7ffe8f145403f38868751))
* **stewardship:** keep a card's second link inside it on a phone ([e76ad60](https://github.com/epiphany40223/parishkit/commit/e76ad60e57ec2e13a67fd73f4228896b371fa04e)), refs [#3568](https://github.com/epiphany40223/parishkit/issues/3568)
* **stewardship:** keep a decision after a No that nobody gave ([aa536ab](https://github.com/epiphany40223/parishkit/commit/aa536aba47642a94157955274ad2670a14c2898f))
* **stewardship:** keep a decision after a No that nobody gave ([19f3c7f](https://github.com/epiphany40223/parishkit/commit/19f3c7f379bc48c26abf9efee67c82c1f6a8b8b2)), refs [#3495](https://github.com/epiphany40223/parishkit/issues/3495)
* **stewardship:** keep a time's second refusal under its box ([9b6eec7](https://github.com/epiphany40223/parishkit/commit/9b6eec7db4cb097b171863ec68647c2e7d573117)), refs [#3451](https://github.com/epiphany40223/parishkit/issues/3451)
* **stewardship:** keep an open limitation on the list ([d3fab02](https://github.com/epiphany40223/parishkit/commit/d3fab0277d274fb8b69b29db7132b9d4b6648861))
* **stewardship:** keep an open limitation on the list ([f73941a](https://github.com/epiphany40223/parishkit/commit/f73941a6e83ffa710629ed64052e3b70839212cb)), refs [#3497](https://github.com/epiphany40223/parishkit/issues/3497)
* **stewardship:** keep details withheld after a No nobody gave ([355a030](https://github.com/epiphany40223/parishkit/commit/355a0301f9c6b2aa427ba22e846c27f2f7b7401c))
* **stewardship:** keep details withheld after a No nobody gave ([2d6be8a](https://github.com/epiphany40223/parishkit/commit/2d6be8a4f40704987ffb1107c2d082d7d872bc65)), refs [#3490](https://github.com/epiphany40223/parishkit/issues/3490)
* **stewardship:** keep the country a Family abroad gave ([2b64927](https://github.com/epiphany40223/parishkit/commit/2b64927ac24f9571ac22d962d9df09a493e77362))
* **stewardship:** keep the country a Family abroad gave ([5c9fe58](https://github.com/epiphany40223/parishkit/commit/5c9fe583fd6172b6bf6092b5645237c22c0ede3d))
* **stewardship:** make the Family form shorter and clearer on phones ([045a08a](https://github.com/epiphany40223/parishkit/commit/045a08a6b73e6829427f2a90eb4153caf4ca8f61))
* **stewardship:** mark a Member the Family was never shown ([093e33b](https://github.com/epiphany40223/parishkit/commit/093e33b8d34d41eecf451345cff640a550e50af6))
* **stewardship:** mark a Member the Family was never shown ([98e4bce](https://github.com/epiphany40223/parishkit/commit/98e4bce521e244228e4136777e2550ae7aa836a7))
* **stewardship:** name an address's country in words ([e4800b3](https://github.com/epiphany40223/parishkit/commit/e4800b3e634b2948b17381b212a2c2a01f485f45))
* **stewardship:** name an address's country in words ([3c1d241](https://github.com/epiphany40223/parishkit/commit/3c1d241cd3526600c777db7f85ac3a2a6af44bb4)), refs [#3587](https://github.com/epiphany40223/parishkit/issues/3587)
* **stewardship:** name mail types and number same-subject emails ([5c3f280](https://github.com/epiphany40223/parishkit/commit/5c3f280b0fd1b7f1c97b099e69db076c0c03052e))
* **stewardship:** no join under "cannot participate" on a stale Submit ([feb6c12](https://github.com/epiphany40223/parishkit/commit/feb6c12c194cc645b55554c2a1e79c32133217b7)), refs [#3371](https://github.com/epiphany40223/parishkit/issues/3371)
* **stewardship:** open an email's answers below the question ([f617b7e](https://github.com/epiphany40223/parishkit/commit/f617b7efe97e8f417c40acb6e6577bce3fccf449))
* **stewardship:** plain words for setup, decisions, Home and step lists ([8dd534f](https://github.com/epiphany40223/parishkit/commit/8dd534f1c713760d48046ed2887aa3d270e4ce71))
* **stewardship:** put a suggested report's time error under its box ([5187d24](https://github.com/epiphany40223/parishkit/commit/5187d242b0102eae17867464401a8c8f9183a068))
* **stewardship:** put a suggested report's time error under its box ([6b919d3](https://github.com/epiphany40223/parishkit/commit/6b919d3a5ff73bb25594efaa96a22496eaa8f835)), refs [#3451](https://github.com/epiphany40223/parishkit/issues/3451)
* **stewardship:** refuse Docker 23, too old for the health checks ([2070ac9](https://github.com/epiphany40223/parishkit/commit/2070ac9cd608afc2f765f99e8574fafa70946581))
* **stewardship:** refuse Docker 23, too old for the health checks ([9cfcca5](https://github.com/epiphany40223/parishkit/commit/9cfcca5dbc25f05a1c93a5ddc04e48fa2da4005e)), refs [#3560](https://github.com/epiphany40223/parishkit/issues/3560)
* **stewardship:** say another tab may have submitted on the ended screen ([0bfb8ff](https://github.com/epiphany40223/parishkit/commit/0bfb8ff0b5b16e09332e2f3c1b9a4a5dc660c175)), refs [#3371](https://github.com/epiphany40223/parishkit/issues/3371)
* **stewardship:** say how many answers are left when Next stops ([ecca344](https://github.com/epiphany40223/parishkit/commit/ecca344bbe3dd711406b45a11ab1ca76b004cb56))
* **stewardship:** say no update check worked, not when one was ([e9cb999](https://github.com/epiphany40223/parishkit/commit/e9cb9991619c974205d7ab9852669527381fd3ea)), refs [#3553](https://github.com/epiphany40223/parishkit/issues/3553)
* **stewardship:** say sign-in, not login, in three alert titles ([05e5608](https://github.com/epiphany40223/parishkit/commit/05e56082fe071d62b93287dec4f7ee96d325faff))
* **stewardship:** say sign-in, not login, in three alert titles ([21320d7](https://github.com/epiphany40223/parishkit/commit/21320d7fd569f48a098e9501301e389a8bec084d)), refs [#3455](https://github.com/epiphany40223/parishkit/issues/3455)
* **stewardship:** say that Slack has no test on Integrations ([1c8b156](https://github.com/epiphany40223/parishkit/commit/1c8b1569aa29f89ffdb0959796d691dcee62b53f)), refs [#3457](https://github.com/epiphany40223/parishkit/issues/3457)
* **stewardship:** say what blocks Go live, and what it checked ([cd347e3](https://github.com/epiphany40223/parishkit/commit/cd347e3467804586ad4c88ff524f50bfc1752155))
* **stewardship:** say which unsendable emails stop going live ([f94d51f](https://github.com/epiphany40223/parishkit/commit/f94d51f9dacd98a7685ba0da4ef0f68f8c332011))
* **stewardship:** show the address check above Go live's buttons ([531e9c2](https://github.com/epiphany40223/parishkit/commit/531e9c25d5ca6fad2a8bf24234662a5e1282b85f))
* **stewardship:** show the box as the Family last answered it ([00bdeb1](https://github.com/epiphany40223/parishkit/commit/00bdeb156f34c12a1193115d6b179d6ac310d092))
* **stewardship:** show the box as the Family last answered it ([0b6108b](https://github.com/epiphany40223/parishkit/commit/0b6108ba0de3d5efc894f67dc3a098e12dd14da7)), refs [#3491](https://github.com/epiphany40223/parishkit/issues/3491)
* **stewardship:** show the form when the first way to give is added ([8d4d7fc](https://github.com/epiphany40223/parishkit/commit/8d4d7fc2c1145047309855405509bb546f9439ac))
* **stewardship:** show the form when the first way to give is added ([9897d5d](https://github.com/epiphany40223/parishkit/commit/9897d5dca7fd099a37fcc24212baa1c65795bcf4))
* **stewardship:** size every reserved error line by its own text ([c9b3daf](https://github.com/epiphany40223/parishkit/commit/c9b3daf69376e5d7bc56e7bf4af217199833c1aa)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** space a Member's contact links 24 px apart ([48fefcb](https://github.com/epiphany40223/parishkit/commit/48fefcbb66ba0b35564908dd796141753bf035bd))
* **stewardship:** space a Member's contact links 24 px apart ([b764176](https://github.com/epiphany40223/parishkit/commit/b764176466b2ed69aa28639b64b7f4b7732078b8))
* **stewardship:** step the parish's headings by 1.25 on the form ([88bf4fb](https://github.com/epiphany40223/parishkit/commit/88bf4fba9666a68589550fb6dedc1a47eb1c2a8f))
* **stewardship:** take less blank room between Family form fields ([bf78438](https://github.com/epiphany40223/parishkit/commit/bf78438b7f8a284de25d5c8fbfee97c6a190ffee))
* **stewardship:** tell Staff which Family answers count ([c765766](https://github.com/epiphany40223/parishkit/commit/c7657666ab46447ab774223548b3a70b79870a4f))
* **stewardship:** trim blank space on two Admin pages ([6dd8b2a](https://github.com/epiphany40223/parishkit/commit/6dd8b2aac4e3ccc8f1bee06a1c2c2a129b6bd10f))
* **stewardship:** use one email name in reviews and lists ([58b4342](https://github.com/epiphany40223/parishkit/commit/58b4342ca24542d3a97caf1df282c6b0aac9eb5d)), refs [#3421](https://github.com/epiphany40223/parishkit/issues/3421)
* **sync:** refuse deep JSON on every Python, not only 3.12 ([eee7d0f](https://github.com/epiphany40223/parishkit/commit/eee7d0f2be4ddbd0aaf44e478f527c07c2114ba7))
* **sync:** refuse deep JSON on every Python, not only 3.12 ([90201e6](https://github.com/epiphany40223/parishkit/commit/90201e638f1a77c3031a535b5f7af7abe3118804)), refs [#3537](https://github.com/epiphany40223/parishkit/issues/3537)

## [1.52.0](https://github.com/epiphany40223/parishkit/compare/stewardship-v1.51.0...stewardship-v1.52.0) (2026-12-19)


### Features

* **help:** add For Administrators and Questions for IT staff ([20a00ec](https://github.com/epiphany40223/parishkit/commit/20a00ec727fbca25354a967d14fe1e073bc7cee1)), refs [#3196](https://github.com/epiphany40223/parishkit/issues/3196)
* **help:** add the For Staff role topic ([b146e3c](https://github.com/epiphany40223/parishkit/commit/b146e3cf719a1f443bad63d908c1d6ebd901dfe0))
* **help:** add the Practising in Testing mode topic ([af77653](https://github.com/epiphany40223/parishkit/commit/af77653159dbdddeab63a9f8c66c635c93f0e17b))
* **help:** end a help topic's page with Linked from ([7354716](https://github.com/epiphany40223/parishkit/commit/7354716d0db264965837aa2289baaba61ad77955))
* **help:** end each campaign guide with Common problems ([357038c](https://github.com/epiphany40223/parishkit/commit/357038cd72bb97c27149c22f13c004fc39645fa1))
* **help:** give every help topic its group ([a45be2b](https://github.com/epiphany40223/parishkit/commit/a45be2b048c729e5f7dfd3a7b04fcfc5ee23134a))
* **help:** lay the help centre out by topic group ([aa16c49](https://github.com/epiphany40223/parishkit/commit/aa16c4960b9d806109d3dc11d9c0fb9c9956b651))
* **help:** lay the help centre out by topic group ([3552d9d](https://github.com/epiphany40223/parishkit/commit/3552d9d87c6e7d20ed2c186e986a098c1b24318b))
* **help:** move the remaining About panels into help topics ([9f30def](https://github.com/epiphany40223/parishkit/commit/9f30def83198d9a3e597dc784eb1f7067f9d663e))
* **help:** open setup and restore review help during them ([848b27e](https://github.com/epiphany40223/parishkit/commit/848b27e235fb44e73500ef09dc65c053adc8b8ac)), refs [#3196](https://github.com/epiphany40223/parishkit/issues/3196)
* **help:** retire the setup and restore review About panels ([ea23c0b](https://github.com/epiphany40223/parishkit/commit/ea23c0b2d4aec2343dddce00c2891e808d91d743)), refs [#3196](https://github.com/epiphany40223/parishkit/issues/3196)
* **stewardship:** convert Ministry follow-up and Data to fix ([2df2a1b](https://github.com/epiphany40223/parishkit/commit/2df2a1bdca683cc5abe6d96d947f56f2294c3479))
* **stewardship:** convert Past campaigns and the report pages ([9e7e0b3](https://github.com/epiphany40223/parishkit/commit/9e7e0b36d17e700fff72558d0176c3cbe66b0cd9))
* **stewardship:** convert Past campaigns and the report pages ([ece132f](https://github.com/epiphany40223/parishkit/commit/ece132fb5b9422a6795525b324f46d5fdf94c8df))
* **stewardship:** convert the Admin error pages to the family look ([3837b41](https://github.com/epiphany40223/parishkit/commit/3837b41ca186496f0d63026eb36f399b04976b27))
* **stewardship:** convert the Parish settings pages to the family look ([f8f2264](https://github.com/epiphany40223/parishkit/commit/f8f22648dd71287d14b75323d638054cc96e11cd))
* **stewardship:** convert the Parish settings pages to the family look ([ceaafb4](https://github.com/epiphany40223/parishkit/commit/ceaafb4eaa1b5ba5802179b83f52b90e4b5f862e))
* **stewardship:** draw the setup wizard's steps in the family look ([f5215be](https://github.com/epiphany40223/parishkit/commit/f5215be435b8142508f45b6aa727473fed0feeb3))
* **stewardship:** draw the setup wizard's steps in the family look ([3e52a78](https://github.com/epiphany40223/parishkit/commit/3e52a781e25061a95dd3ac0a6a0a03c5f72964c1))
* **stewardship:** move the mail pages' About words into help ([44a6fad](https://github.com/epiphany40223/parishkit/commit/44a6faddac8665e92ef1fbd36b6010c354ba14eb)), refs [#3196](https://github.com/epiphany40223/parishkit/issues/3196)
* **stewardship:** retire About panels on schedule and Users pages ([fde74e5](https://github.com/epiphany40223/parishkit/commit/fde74e5706d6accd67b3e3caa7b57a3f4baf92ce)), refs [#3196](https://github.com/epiphany40223/parishkit/issues/3196)
* **stewardship:** retire About panels on the System health pages ([d0b2ecd](https://github.com/epiphany40223/parishkit/commit/d0b2ecdf05f18ee3e422d60bc811a237506aef13))
* **stewardship:** retire About this page on schedule and Users pages ([20ddf71](https://github.com/epiphany40223/parishkit/commit/20ddf71b2129b93971f4a369344d37369c13d564))
* **stewardship:** retire About this page on the Integrations pages ([68d7e28](https://github.com/epiphany40223/parishkit/commit/68d7e288e49f82952854b1c35c9897f1e6648301)), refs [#3196](https://github.com/epiphany40223/parishkit/issues/3196)
* **stewardship:** retire About this page on the mail pages ([a63df4c](https://github.com/epiphany40223/parishkit/commit/a63df4c240de5a40af9c3dc3e1ca755775ed3a1f))
* **stewardship:** retire About this page on the Report emails pages ([433af9a](https://github.com/epiphany40223/parishkit/commit/433af9a064ef062b4d4de6bee4b49621299f3aa6)), refs [#3196](https://github.com/epiphany40223/parishkit/issues/3196)
* **stewardship:** retire Campaign setup's About this page panels ([11c37ee](https://github.com/epiphany40223/parishkit/commit/11c37ee850f68523520728ed603587c506774814)), refs [#3196](https://github.com/epiphany40223/parishkit/issues/3196)
* **stewardship:** retire the go-live pages' About this page panels ([905a280](https://github.com/epiphany40223/parishkit/commit/905a28092bb3d843bb0b885ee757fb172d070b91)), refs [#3196](https://github.com/epiphany40223/parishkit/issues/3196)
* **stewardship:** retire the mail pages' About panels ([d584e46](https://github.com/epiphany40223/parishkit/commit/d584e465dc2f5d022b1d0c53b6e2dfc1d15bfbda)), refs [#3196](https://github.com/epiphany40223/parishkit/issues/3196)
* **stewardship:** show cannot participate under Not now too ([04311ba](https://github.com/epiphany40223/parishkit/commit/04311bac21de1a2a1f40b9101e8a699ea45eb997))
* **stewardship:** show cannot participate under Not now too ([022b9f3](https://github.com/epiphany40223/parishkit/commit/022b9f37385635a5dcb320858c9eb4e1c5739118))


### Bug Fixes

* **help:** say the ParishSoft key also writes census changes ([8ef93f2](https://github.com/epiphany40223/parishkit/commit/8ef93f2644d0e2b2d7fa4cd3c0f21b87cfe7ab5e))
* **help:** say the ParishSoft key also writes census changes ([08a964a](https://github.com/epiphany40223/parishkit/commit/08a964a8c3f01f96636570867a06810b2e94b81a)), refs [#3415](https://github.com/epiphany40223/parishkit/issues/3415)
* **stewardship:** always start web in the dev deploy ([e7f2c0e](https://github.com/epiphany40223/parishkit/commit/e7f2c0e871eaad790de08d3f3be19b9be3c5f5c8))
* **stewardship:** always start web in the dev deploy ([5289a69](https://github.com/epiphany40223/parishkit/commit/5289a69de0644cc790f4d0cb8bbd9127e9e04346))
* **stewardship:** assert static strip work, not wall-clock time ([5e66f76](https://github.com/epiphany40223/parishkit/commit/5e66f76743f03a55527cd8ce85f63dc12ad59f2b))
* **stewardship:** assert static strip work, not wall-clock time ([a3091c7](https://github.com/epiphany40223/parishkit/commit/a3091c72f9e141bf972e86e2ae85ba9fede1bfd3))
* **stewardship:** draw every form page's checkbox rows one way ([8c356af](https://github.com/epiphany40223/parishkit/commit/8c356af6f536558daee58f2442e4676b869cdf5e)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** draw every form page's fields one way ([751759f](https://github.com/epiphany40223/parishkit/commit/751759f07e5840cd3f2b0f922761ebb4f8b259c8))
* **stewardship:** draw One at a time as an ordinary panel ([6af79c6](https://github.com/epiphany40223/parishkit/commit/6af79c62cce91a9fa2a68cd74af84e14554d8fc4)), refs [#3418](https://github.com/epiphany40223/parishkit/issues/3418)
* **stewardship:** drop the colon after a link card's stages ([7f6aa38](https://github.com/epiphany40223/parishkit/commit/7f6aa389e5c2981c9a0776e63d85159472f7528b)), refs [#3418](https://github.com/epiphany40223/parishkit/issues/3418)
* **stewardship:** empty worklists say so once and export nothing ([e5467b9](https://github.com/epiphany40223/parishkit/commit/e5467b9719f91a6e44ad721a18b51a8dae4fda66))
* **stewardship:** fit a leader's steps on a phone at 200% text ([4c4df00](https://github.com/epiphany40223/parishkit/commit/4c4df004b436f3f0f07af60ee9ecf227eb11f6f0)), refs [#3447](https://github.com/epiphany40223/parishkit/issues/3447)
* **stewardship:** fit a leader's steps on a phone with enlarged text ([d6cb599](https://github.com/epiphany40223/parishkit/commit/d6cb5997f1708e3c559ced25f01350ead8fedbb6))
* **stewardship:** fit Admin tables, tabs and filters at 1366 and 320 px ([a5bbfd6](https://github.com/epiphany40223/parishkit/commit/a5bbfd62b013e97377658a024f8d61888a3bc9cd))
* **stewardship:** fit Home and review work on a phone at 200% text ([79950c3](https://github.com/epiphany40223/parishkit/commit/79950c33d19cfdbf88bd82c77248b20a4da4bbb8)), refs [#3418](https://github.com/epiphany40223/parishkit/issues/3418)
* **stewardship:** freeze processes while stopping a job's tree ([995163c](https://github.com/epiphany40223/parishkit/commit/995163c5d5a74dc39995234ba7eb0ff7275446ea))
* **stewardship:** give a leader's Step 2 one primary button ([6bbf4f9](https://github.com/epiphany40223/parishkit/commit/6bbf4f9c61af2b6856552cfa2704642d2c250f0a)), refs [#3418](https://github.com/epiphany40223/parishkit/issues/3418)
* **stewardship:** give Parish settings and Integrations .form-fields ([22e4bc4](https://github.com/epiphany40223/parishkit/commit/22e4bc4cee568c0e4b00a6f13e7ca05976688ab9)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** keep a table caption within its scrolling box ([bdfdcf8](https://github.com/epiphany40223/parishkit/commit/bdfdcf89f7a1f76426dcb1fdadaf8ac7f2cc2813))
* **stewardship:** keep card labels whole and use one primary button ([ebbd12d](https://github.com/epiphany40223/parishkit/commit/ebbd12d826bc65de9c164517bc0bbd046a9040e4))
* **stewardship:** keep link card names whole on narrow cards ([b9a9abb](https://github.com/epiphany40223/parishkit/commit/b9a9abb8fe1ea6afdea0faba2cf18266d833453f)), refs [#3418](https://github.com/epiphany40223/parishkit/issues/3418)
* **stewardship:** keep the error page when its menu cannot be drawn ([bc5101e](https://github.com/epiphany40223/parishkit/commit/bc5101e876c35b8c0f9a34e36e54ff0e8aeea782))
* **stewardship:** keep the error page when its menu cannot be drawn ([251a41e](https://github.com/epiphany40223/parishkit/commit/251a41e3bb523449f0128146ab06a96279728338))
* **stewardship:** keep wizard focus clear of the pinned bottom row ([a89dcd1](https://github.com/epiphany40223/parishkit/commit/a89dcd186b3454850bc29c342ccd38bd9aaf8a35))
* **stewardship:** make every form page's labels 1.5rem tall ([03aa7c8](https://github.com/epiphany40223/parishkit/commit/03aa7c83a4294f534b80b6be737caf2e16b73724)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** offer no export of an empty worklist ([7c04022](https://github.com/epiphany40223/parishkit/commit/7c040228201e262689a70d17f3d2cad785a8aee2)), refs [#3427](https://github.com/epiphany40223/parishkit/issues/3427)
* **stewardship:** put every form field's errors under its box ([7a667ea](https://github.com/epiphany40223/parishkit/commit/7a667ea092db88d1fc67924a661ff609023c048d)), refs [#2804](https://github.com/epiphany40223/parishkit/issues/2804)
* **stewardship:** reflow the review wizard's buttons with large text ([b1b8368](https://github.com/epiphany40223/parishkit/commit/b1b8368c1c2f77871724fb7e3a3b82660cba95b2))
* **stewardship:** reflow the review wizard's buttons with large text ([734b0ba](https://github.com/epiphany40223/parishkit/commit/734b0ba1e9796e83172f48be7994d3f409b01192)), refs [#3433](https://github.com/epiphany40223/parishkit/issues/3433)
* **stewardship:** say an empty worklist is empty only once ([df23e13](https://github.com/epiphany40223/parishkit/commit/df23e134961eea54bd2a48c83fa9c4a04e2a25e7)), refs [#3427](https://github.com/epiphany40223/parishkit/issues/3427)
* **stewardship:** show Past campaigns' import in its campaign cell ([711102e](https://github.com/epiphany40223/parishkit/commit/711102ef4620deaecf37a82d2e69fcca429dfaa7))
* **stewardship:** show the whole name in the review wizard on a phone ([f8ab823](https://github.com/epiphany40223/parishkit/commit/f8ab823623e93b04cddfed126a5d857a78e3c478))
* **stewardship:** show the whole name in the review wizard on a phone ([904ba96](https://github.com/epiphany40223/parishkit/commit/904ba96811a4c4fdef386f6bdced2c7458cfe210))
* **stewardship:** size worklist filter menus to their choices ([3b4d392](https://github.com/epiphany40223/parishkit/commit/3b4d3928d506494d4d7d102af147a5cc9a93d789))
* **stewardship:** wrap a New Member's decisions with large text ([af45df4](https://github.com/epiphany40223/parishkit/commit/af45df4af1ae619b8d37b37eba48e724b3381538))
* **stewardship:** wrap a New Member's decisions with large text ([e3980fd](https://github.com/epiphany40223/parishkit/commit/e3980fd1e7305ed04ac609d2d484fca1a4874beb)), refs [#3435](https://github.com/epiphany40223/parishkit/issues/3435)
* **ui:** fade a tab row's end while more tabs follow ([852fdae](https://github.com/epiphany40223/parishkit/commit/852fdaeb47e627864160d0f04b25c5c259799679))


### Performance Improvements

* **stewardship:** read the current Ministry leaders with JIT off ([3446c7a](https://github.com/epiphany40223/parishkit/commit/3446c7a6e1630e1a37fc71250c87932458bbd6b4))

## [1.51.0](https://github.com/epiphany40223/parishkit/compare/stewardship-v1.50.0...stewardship-v1.51.0) (2026-12-18)


### Features

* **stewardship:** add buttons in the page and email editor ([5b9b3b0](https://github.com/epiphany40223/parishkit/commit/5b9b3b0f611d489533792b40187dc12d3030b493))
* **stewardship:** add buttons in the page and email editor ([1ac1f50](https://github.com/epiphany40223/parishkit/commit/1ac1f500a928ca1ea0d30ff96dd7d45980ff8ca7)), refs [#3357](https://github.com/epiphany40223/parishkit/issues/3357)
* **stewardship:** add links in the page and email editor ([c01d12b](https://github.com/epiphany40223/parishkit/commit/c01d12b41f68ab729bd3b550bbaaeca43b37db81))
* **stewardship:** add links in the page and email editor ([56a320d](https://github.com/epiphany40223/parishkit/commit/56a320dffe2bb90c1546731768557610b51cfdb4)), refs [#3268](https://github.com/epiphany40223/parishkit/issues/3268)
* **stewardship:** choose which Ministry roles count as active ([544f959](https://github.com/epiphany40223/parishkit/commit/544f9591b9568cf43158a611506835a7ef9c954e))
* **stewardship:** choose which Ministry roles count as active ([147998e](https://github.com/epiphany40223/parishkit/commit/147998e76ed85519fdae17854bb127eb434599b3)), refs [#3369](https://github.com/epiphany40223/parishkit/issues/3369)
* **stewardship:** compact Continue and Stop rows in the Family form ([4aee33d](https://github.com/epiphany40223/parishkit/commit/4aee33d19a0c5d96b2db031eaa336a0261a9221b))
* **stewardship:** compact Continue and Stop rows in the Family form ([e3261de](https://github.com/epiphany40223/parishkit/commit/e3261def69fcb6001549ac845ad7bb8cd0339aed)), refs [#3040](https://github.com/epiphany40223/parishkit/issues/3040)
* **stewardship:** insert images in the page and email editor ([9b66f65](https://github.com/epiphany40223/parishkit/commit/9b66f6539169a6fbcf7a00193918314f07223e9f))
* **stewardship:** insert images in the page and email editor ([f826f5c](https://github.com/epiphany40223/parishkit/commit/f826f5ce5a0f2df7f214010d51df40175d5b3822)), refs [#3268](https://github.com/epiphany40223/parishkit/issues/3268)
* **stewardship:** keep a response whose Ministry part is refused ([00769bd](https://github.com/epiphany40223/parishkit/commit/00769bd11fa6b1096aaf2bf153497d30a2ac9a51)), refs [#3307](https://github.com/epiphany40223/parishkit/issues/3307)
* **stewardship:** list a Family name's heads in household order ([f94083c](https://github.com/epiphany40223/parishkit/commit/f94083c589b3996d53289aa66aed116b6276e59f))
* **stewardship:** make the Family form's pages read alike ([3169449](https://github.com/epiphany40223/parishkit/commit/3169449994f6ed28fd62279ef1a8a120f4c5dd81))
* **stewardship:** make the Family form's pages read alike ([aef9e55](https://github.com/epiphany40223/parishkit/commit/aef9e5554fd72d2783361d0528dfda4cece41926))
* **stewardship:** mark both Member card questions as required ([5943a6d](https://github.com/epiphany40223/parishkit/commit/5943a6d782d9860406fad0eb192970a78fb95813))
* **stewardship:** mark both Member card questions as required ([26898df](https://github.com/epiphany40223/parishkit/commit/26898df1f3fdf773409a639810a03393fdf60e1f)), refs [#3319](https://github.com/epiphany40223/parishkit/issues/3319)
* **stewardship:** require an answer on every Member card ([f014f06](https://github.com/epiphany40223/parishkit/commit/f014f065bcf7e646449746628832640f8c6205cb))
* **stewardship:** set aside ignored requests, keep refused submits ([68e50d8](https://github.com/epiphany40223/parishkit/commit/68e50d8bd6d3051a0ae0623500018d8eec4bfecc))
* **stewardship:** show what changed first in every Review section ([72f7e4a](https://github.com/epiphany40223/parishkit/commit/72f7e4a0b020107f471cf37ca0d18666daa98e60))
* **stewardship:** show what changed first in every Review section ([c953b08](https://github.com/epiphany40223/parishkit/commit/c953b08216760849344806f861972feba3501a2a))
* **stewardship:** tell Administrators when a Family's submit fails ([08a7ee4](https://github.com/epiphany40223/parishkit/commit/08a7ee49dfe872f0e45ad4ac5144baa3cf3e6296))
* **stewardship:** tell Administrators when a Family's submit fails ([8bb5a06](https://github.com/epiphany40223/parishkit/commit/8bb5a0649234805aff3af8c56141787630f64a49)), refs [#3317](https://github.com/epiphany40223/parishkit/issues/3317)
* **ui:** keep a table's row actions in view on a phone ([f5cf037](https://github.com/epiphany40223/parishkit/commit/f5cf037f4a15671a9cef76a2001a0c3d60116616))
* **ui:** keep a table's row actions in view on a phone ([ac765ae](https://github.com/epiphany40223/parishkit/commit/ac765aeb2194b2eb442674755f8caf0e3d45edf9)), refs [#3277](https://github.com/epiphany40223/parishkit/issues/3277)


### Bug Fixes

* **security:** move PostgreSQL to a build with Debian's glibc fixes ([7606bfe](https://github.com/epiphany40223/parishkit/commit/7606bfe1961d674bac955d0576d237a87351824e))
* **stewardship:** answer a changed household with a fresh form ([fff93b4](https://github.com/epiphany40223/parishkit/commit/fff93b4eec5a6d521c3c61c4424553a6980d1b30))
* **stewardship:** answer a changed household with a fresh form ([2efcf00](https://github.com/epiphany40223/parishkit/commit/2efcf008b37a9e71995c6e925bf9611c4b51ed87))
* **stewardship:** confirm a value that Staff removed in ParishSoft ([00739f6](https://github.com/epiphany40223/parishkit/commit/00739f607b9c2f5621d630e600e06467e6239680)), refs [#3293](https://github.com/epiphany40223/parishkit/issues/3293)
* **stewardship:** confirm removed values and keep one open change ([61f768b](https://github.com/epiphany40223/parishkit/commit/61f768b34d69007e853dc3f09d5c865874f2036e))
* **stewardship:** focus the reason of a refused held-email step ([847f5fd](https://github.com/epiphany40223/parishkit/commit/847f5fdc9b46f3b8fd0668771c32e561be12937c))
* **stewardship:** focus the reason of a refused held-email step ([1e7ad3c](https://github.com/epiphany40223/parishkit/commit/1e7ad3c3ce23e4bc9c8f93966fed0aa6dbf620ec)), refs [#3119](https://github.com/epiphany40223/parishkit/issues/3119)
* **stewardship:** judge a submit's Ministry requests by one rule ([31e8570](https://github.com/epiphany40223/parishkit/commit/31e857046db1fee8374f716103768cdf75a6319a))
* **stewardship:** judge a submit's Ministry requests by one rule ([d53fa79](https://github.com/epiphany40223/parishkit/commit/d53fa79bf2602dfe8e54bd864160e2cd0aae3d4b)), refs [#3307](https://github.com/epiphany40223/parishkit/issues/3307) [#3312](https://github.com/epiphany40223/parishkit/issues/3312) [#3315](https://github.com/epiphany40223/parishkit/issues/3315) [#3316](https://github.com/epiphany40223/parishkit/issues/3316) [#3325](https://github.com/epiphany40223/parishkit/issues/3325)
* **stewardship:** keep a cleared value from showing as a Conflict ([3440a51](https://github.com/epiphany40223/parishkit/commit/3440a512df1312a0d7d3783f697b6460ab6e95f7))
* **stewardship:** keep a cleared value from showing as a Conflict ([cf1dc47](https://github.com/epiphany40223/parishkit/commit/cf1dc47a4e902b91460b0b6090540f0011365d0f)), refs [#3327](https://github.com/epiphany40223/parishkit/issues/3327)
* **stewardship:** keep a space beside an image at a line's edge ([585fe38](https://github.com/epiphany40223/parishkit/commit/585fe388dbbd314e1cb2a9248587faf9b745582c))
* **stewardship:** keep a space beside an image at a line's edge ([fc4fc04](https://github.com/epiphany40223/parishkit/commit/fc4fc04b4d0c86fc389251af91f621337a874709)), refs [#3348](https://github.com/epiphany40223/parishkit/issues/3348)
* **stewardship:** keep an ignored New Member's tab on the Family hub ([bf6d862](https://github.com/epiphany40223/parishkit/commit/bf6d862506f2f853db5c604bb41b8e54d3a5022c)), refs [#3307](https://github.com/epiphany40223/parishkit/issues/3307)
* **stewardship:** keep focus when a held email preview opens ([3df5d05](https://github.com/epiphany40223/parishkit/commit/3df5d05095af144207280bddf7a01540f396d9a9))
* **stewardship:** keep focus when a held email preview opens ([9756a99](https://github.com/epiphany40223/parishkit/commit/9756a99a0cc6bd7c73a6fff434cf26eea5d2093e))
* **stewardship:** keep one open change for a field after an undo ([ecef6c0](https://github.com/epiphany40223/parishkit/commit/ecef6c0b3d4ecdd10f75ff586118a77fd286c9f7)), refs [#3295](https://github.com/epiphany40223/parishkit/issues/3295)
* **stewardship:** say when a Family removed an entered New Member ([efc083e](https://github.com/epiphany40223/parishkit/commit/efc083eb9d01b9174b48ae6625bc316f00931590)), refs [#3310](https://github.com/epiphany40223/parishkit/issues/3310)
* **stewardship:** set aside an ignored New Member's Ministry requests ([ca8dc43](https://github.com/epiphany40223/parishkit/commit/ca8dc43bfe536b4230ff391c7e0918fb99eceb91)), refs [#3307](https://github.com/epiphany40223/parishkit/issues/3307)


### Performance Improvements

* **stewardship:** name a decided request without reading the whole list ([d1a83c3](https://github.com/epiphany40223/parishkit/commit/d1a83c33bc6ee93681be30c1b6697a302611d45d)), refs [#3307](https://github.com/epiphany40223/parishkit/issues/3307)

## [1.50.0](https://github.com/epiphany40223/parishkit/compare/stewardship-v1.49.0...stewardship-v1.50.0) (2026-12-16)


### Features

* **stewardship:** make the content editor's tools work ([9362373](https://github.com/epiphany40223/parishkit/commit/9362373ca2b949a748955b5a67e6d93e7f736c1c)), refs [#3268](https://github.com/epiphany40223/parishkit/issues/3268)
* **stewardship:** make the page and email editor's tools work ([f84eaef](https://github.com/epiphany40223/parishkit/commit/f84eaef23bf8a6743b7c0616345b7c94e7e311e7))
* **stewardship:** name the mistake in a refused page or email text ([d6594ac](https://github.com/epiphany40223/parishkit/commit/d6594ac6d96b0be3baa6fa14668628dcd0d89da2)), refs [#3268](https://github.com/epiphany40223/parishkit/issues/3268)
* **stewardship:** remove the mailing address from the Family form ([b75eed0](https://github.com/epiphany40223/parishkit/commit/b75eed0d20e347abb2b9930c07c1879f72657c51))
* **stewardship:** show the Family's Registration date ([4fb77c4](https://github.com/epiphany40223/parishkit/commit/4fb77c4987a30ac6a5a03df0cd62035215b9a29a))
* **stewardship:** show the Family's Registration date ([c84e19d](https://github.com/epiphany40223/parishkit/commit/c84e19d4b0e7b0b3ddd3e6d9dfb027e9b971127d)), refs [#3306](https://github.com/epiphany40223/parishkit/issues/3306)
* **stewardship:** start the email opt-out from ParishSoft ([efd10a8](https://github.com/epiphany40223/parishkit/commit/efd10a8c5ca65605298862f8671a32650a2024bb))
* **stewardship:** tell Staff when a Family takes back a report ([072e89f](https://github.com/epiphany40223/parishkit/commit/072e89fe2b3e84f036eda047697a74c4dd7ab9e2))
* **stewardship:** tell Staff when a Family takes back a report ([65b6ef2](https://github.com/epiphany40223/parishkit/commit/65b6ef2ca5faa063bbb9b50b9d7a12ef01f95f3d)), refs [#3292](https://github.com/epiphany40223/parishkit/issues/3292)
* **stewardship:** tell Staff when a Family takes back an entry ([3dd52df](https://github.com/epiphany40223/parishkit/commit/3dd52df638cf0e381ee05c615ea75b87c99b03fb))

## [1.49.0](https://github.com/epiphany40223/parishkit/compare/stewardship-v1.48.0...stewardship-v1.49.0) (2026-12-16)


### Features

* **help:** grey out help panel links the menu greys out ([2af576f](https://github.com/epiphany40223/parishkit/commit/2af576f03c1cc86d565181a6b2b9685fd711022e))
* **help:** grey out help panel links the menu greys out ([db22766](https://github.com/epiphany40223/parishkit/commit/db2276618fb34177f37d3b9a8a5ccf46bb9c8aeb))
* **stewardship:** allow a pledge period that overlaps the campaign ([d9837b8](https://github.com/epiphany40223/parishkit/commit/d9837b84776fe9c300ff436d680722e6df69d613))
* **stewardship:** close a one-Family list once that Family is added ([76a673d](https://github.com/epiphany40223/parishkit/commit/76a673db6650e139793448f1f25b6ad4af1b82ae)), refs [#3227](https://github.com/epiphany40223/parishkit/issues/3227)
* **stewardship:** edit Share options as a table ([d4d5901](https://github.com/epiphany40223/parishkit/commit/d4d59016021e148a1252c490762673c4d09be616))
* **stewardship:** edit Share options as a table ([1cc2c9c](https://github.com/epiphany40223/parishkit/commit/1cc2c9c27ef817a93e21f217253fb1d8bc077c99)), refs [#2995](https://github.com/epiphany40223/parishkit/issues/2995)
* **stewardship:** give Welcome's answer a panel and shorten two default texts ([3de5dec](https://github.com/epiphany40223/parishkit/commit/3de5dec614432e835b0517c3ef19990dabb5654b))
* **stewardship:** hide giving history when "cannot contribute" is set ([de04571](https://github.com/epiphany40223/parishkit/commit/de04571b7b8850c69de2ac6fb7d6bb522475dceb)), refs [#3276](https://github.com/epiphany40223/parishkit/issues/3276)
* **stewardship:** keep the Welcome text before the answer's panel ([cfd85d2](https://github.com/epiphany40223/parishkit/commit/cfd85d2a252dc0c311a630bd83b2d875e73c8e72)), refs [#3091](https://github.com/epiphany40223/parishkit/issues/3091)
* **stewardship:** lay out Preview and test email for campaign leaders ([357a343](https://github.com/epiphany40223/parishkit/commit/357a3433ae309e2f56d76c0de51611e4dcda2f20)), refs [#3227](https://github.com/epiphany40223/parishkit/issues/3227)
* **stewardship:** lay out Preview and test email for leaders ([5aa89eb](https://github.com/epiphany40223/parishkit/commit/5aa89eb49aabf998162b6a6e3243c533a6cf4069))
* **stewardship:** mark the Family values in on-page email samples ([de18a07](https://github.com/epiphany40223/parishkit/commit/de18a0735c47fd3f4283e8b148488c63fbf80e89)), refs [#3227](https://github.com/epiphany40223/parishkit/issues/3227)
* **stewardship:** optional spoken language, no empty registration date ([e3aae5a](https://github.com/epiphany40223/parishkit/commit/e3aae5a598099289cda231b67cd4030c27ce8865))
* **stewardship:** order report email blocks with a Position menu ([4acdb82](https://github.com/epiphany40223/parishkit/commit/4acdb8249b702d2f13f627c5e85e5e53719428ec))
* **stewardship:** order report email blocks with a Position menu ([619de76](https://github.com/epiphany40223/parishkit/commit/619de76df6b3e0a7c2602e75d1e69ac0d20220f2)), refs [#3279](https://github.com/epiphany40223/parishkit/issues/3279)
* **stewardship:** prefill the home address from ParishSoft ([4235c92](https://github.com/epiphany40223/parishkit/commit/4235c927f0f1e18b98902077c9c015d3379cc4ca))
* **stewardship:** prefill the home address from ParishSoft ([46433ed](https://github.com/epiphany40223/parishkit/commit/46433ed316a050096b545db2d6b904b03ccdbf3c)), refs [#3257](https://github.com/epiphany40223/parishkit/issues/3257)
* **stewardship:** put the Welcome page's answer before its text ([c66bf76](https://github.com/epiphany40223/parishkit/commit/c66bf76b0d672a0f400e190174aae1f3a2036f93)), refs [#3091](https://github.com/epiphany40223/parishkit/issues/3091)
* **stewardship:** recap the response on the Family Thank You page ([6e0eca5](https://github.com/epiphany40223/parishkit/commit/6e0eca52547bebdd9e7588978bbc0db28e4875a3))
* **stewardship:** recap the response on the Family Thank You page ([596f237](https://github.com/epiphany40223/parishkit/commit/596f237fe2cd3f76adef8fab208ab7e56b3da54e)), refs [#3092](https://github.com/epiphany40223/parishkit/issues/3092)
* **stewardship:** redesign Try this email as real Families ([b047777](https://github.com/epiphany40223/parishkit/commit/b0477774ba1e0eb1253696097ab65bab4ce3e1a1))
* **stewardship:** redesign Try this email as real Families ([fd2046c](https://github.com/epiphany40223/parishkit/commit/fd2046c58ee202fad94b8800ef18e8bb42c39ad5))
* **stewardship:** say how many Families have responded in emails ([07d1eeb](https://github.com/epiphany40223/parishkit/commit/07d1eeb354d1f471a003d305a56ac6ff8a0a33e7))
* **stewardship:** say how many Families have responded in emails ([e0b94aa](https://github.com/epiphany40223/parishkit/commit/e0b94aa175ed9fdb0ccb60f5cd47e2af101276c0)), refs [#3261](https://github.com/epiphany40223/parishkit/issues/3261)
* **stewardship:** shorten the default Welcome and Financial texts ([3da9237](https://github.com/epiphany40223/parishkit/commit/3da9237b3229cf1fa6e85cd691a5fc20e30afb09)), refs [#3091](https://github.com/epiphany40223/parishkit/issues/3091)
* **stewardship:** show what Families will see on Share options ([2b8c012](https://github.com/epiphany40223/parishkit/commit/2b8c012d8500d945772219807bfe222b5ca0562c))
* **stewardship:** show what Families will see on Share options ([db32cbd](https://github.com/epiphany40223/parishkit/commit/db32cbd64d8a96bdb59c6fa1abf1b4ef88d4f924)), refs [#2995](https://github.com/epiphany40223/parishkit/issues/2995)
* **ui:** add shared drag to reorder for lists ([4c28142](https://github.com/epiphany40223/parishkit/commit/4c28142d25d3cd4f48e69894e4da8f0e4e9e410f)), refs [#2995](https://github.com/epiphany40223/parishkit/issues/2995)
* **ui:** let a drag to reorder list hold a row last ([e3be4ae](https://github.com/epiphany40223/parishkit/commit/e3be4aef36d82cefb4c0e4165a5ca34bf17c45f2)), refs [#3279](https://github.com/epiphany40223/parishkit/issues/3279)
* **ui:** put each sidebar menu group in its own box ([d0e34ff](https://github.com/epiphany40223/parishkit/commit/d0e34ffff7bef48719ac9b14ff4294700ad968c9))
* **ui:** put each sidebar menu group in its own box ([b6377d1](https://github.com/epiphany40223/parishkit/commit/b6377d1ff1aa9cabb0e4000d0646832f3788ec6b)), refs [#3263](https://github.com/epiphany40223/parishkit/issues/3263)


### Bug Fixes

* **stewardship:** draw the trash can for Remove on Past campaigns ([2b528ad](https://github.com/epiphany40223/parishkit/commit/2b528adf21a0ebd0c1ef37c040c7bffe9915b770))
* **stewardship:** draw the trash can for Remove on Past campaigns ([7b16498](https://github.com/epiphany40223/parishkit/commit/7b1649828f788d247ee647b16568f5ce2db36dc7))
* **stewardship:** draw the trash can on a chosen Family's Remove ([535ec36](https://github.com/epiphany40223/parishkit/commit/535ec366011ccb6ce8ea5fc32f039c3a73a64d94)), refs [#3227](https://github.com/epiphany40223/parishkit/issues/3227)
* **stewardship:** explain the highlighted values in the content review ([0204f13](https://github.com/epiphany40223/parishkit/commit/0204f130a3f3b40255df7d3a2fa1d7e21e5a1ef0)), refs [#3227](https://github.com/epiphany40223/parishkit/issues/3227)
* **stewardship:** give dialog refusals the refusal levels ([b9188a4](https://github.com/epiphany40223/parishkit/commit/b9188a49359ee8dcd4eca68da0accdbe3d1e4f1a))
* **stewardship:** give dialog refusals the refusal levels ([f663ac1](https://github.com/epiphany40223/parishkit/commit/f663ac18fc451b881a03191c2e513a7708f6a2a8)), refs [#3198](https://github.com/epiphany40223/parishkit/issues/3198)
* **stewardship:** highlight Family values in a subject like in the body ([179cfee](https://github.com/epiphany40223/parishkit/commit/179cfeec1b766504d9b673eda8ea37095395cf8c))
* **stewardship:** highlight Family values in a subject like in the body ([1495f7d](https://github.com/epiphany40223/parishkit/commit/1495f7d6691dad60c192bbcfde3886b990b9de0d)), refs [#3291](https://github.com/epiphany40223/parishkit/issues/3291)
* **stewardship:** hold "cannot contribute" still and hide all the pledge panel with it ([245dbb8](https://github.com/epiphany40223/parishkit/commit/245dbb8c3cfd458e3c2b61392d9efe1a29c94271))
* **stewardship:** hold the page still when "cannot contribute" changes ([1fb4f6f](https://github.com/epiphany40223/parishkit/commit/1fb4f6f6491af1a9ff9e5a421d5c1fc7e465ca25)), refs [#3251](https://github.com/epiphany40223/parishkit/issues/3251)
* **stewardship:** keep Submit at the right on the Family Review ([4fa6c9b](https://github.com/epiphany40223/parishkit/commit/4fa6c9bd021bf2cf58acfd5d759173ac75c231c5))
* **stewardship:** keep Submit at the right on the Family Review ([3ec01a5](https://github.com/epiphany40223/parishkit/commit/3ec01a534a1640bf8a2de2810800538db609daec)), refs [#3087](https://github.com/epiphany40223/parishkit/issues/3087)
* **stewardship:** name the sample test in Go live's Check ([43adbc7](https://github.com/epiphany40223/parishkit/commit/43adbc78402201f37df5d22a8c03b32d769eb2f3)), refs [#3227](https://github.com/epiphany40223/parishkit/issues/3227) [#3226](https://github.com/epiphany40223/parishkit/issues/3226)
* **stewardship:** reload a form whose definition changed under it ([b64e847](https://github.com/epiphany40223/parishkit/commit/b64e8479e8b72b6ce04bb222f97cc2d3ca43d638))
* **stewardship:** reload a form whose definition changed under it ([133f260](https://github.com/epiphany40223/parishkit/commit/133f2606e6bd44ec329a4d1c2fb897a5abda1197))
* **stewardship:** say Fix DUID and Add DUID on the census worklist ([94df270](https://github.com/epiphany40223/parishkit/commit/94df27008e3cdbc8cfc43f599675fc31a3077b3d))
* **stewardship:** say Fix DUID and Add DUID on the census worklist ([04580c1](https://github.com/epiphany40223/parishkit/commit/04580c10c46650cdb3b58dcb773da02d20adae72))

## [1.48.0](https://github.com/epiphany40223/parishkit/releases/tag/stewardship-v1.48.0)

This release and the ones before it are described in their
[GitHub Releases](https://github.com/epiphany40223/parishkit/releases).
