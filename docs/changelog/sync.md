# Sync changelog

<!-- pyml disable-num-lines 1000000 md012,md022,md024-->

Release Please writes this file in each release pull request
([Versioning and releases](../specs/intro/spec.md#versioning-and-releases));
do not edit it by hand.

## 0.1.0 (2026-12-26)


### Features

* **stewardship:** add a command that compares a database's schema ([ebe32b1](https://github.com/epiphany40223/parishkit/commit/ebe32b18a5fc22eb6c6ee81dbb9fe855556260cc))
* **stewardship:** add buttons in the page and email editor ([5b9b3b0](https://github.com/epiphany40223/parishkit/commit/5b9b3b0f611d489533792b40187dc12d3030b493)), refs [#3357](https://github.com/epiphany40223/parishkit/issues/3357)
* **stewardship:** add links in the page and email editor ([c01d12b](https://github.com/epiphany40223/parishkit/commit/c01d12b41f68ab729bd3b550bbaaeca43b37db81)), refs [#3268](https://github.com/epiphany40223/parishkit/issues/3268)
* **stewardship:** edit Share options as a table ([d4d5901](https://github.com/epiphany40223/parishkit/commit/d4d59016021e148a1252c490762673c4d09be616))
* **stewardship:** insert images in the page and email editor ([9b66f65](https://github.com/epiphany40223/parishkit/commit/9b66f6539169a6fbcf7a00193918314f07223e9f)), refs [#3268](https://github.com/epiphany40223/parishkit/issues/3268)
* **stewardship:** let a parish order the Family form's pages ([f7d7606](https://github.com/epiphany40223/parishkit/commit/f7d760659b8a8e8bd646d376d85aed6d9cd9b2fe)), refs [#1063](https://github.com/epiphany40223/parishkit/issues/1063)
* **stewardship:** list a Family name's heads in household order ([f94083c](https://github.com/epiphany40223/parishkit/commit/f94083c589b3996d53289aa66aed116b6276e59f)), refs [#3300](https://github.com/epiphany40223/parishkit/issues/3300)
* **stewardship:** list heads of household first among a Family ([642469d](https://github.com/epiphany40223/parishkit/commit/642469d7d79b1854ec259bb1a49328a77ac71577))
* **stewardship:** make the content editor's tools work ([9362373](https://github.com/epiphany40223/parishkit/commit/9362373ca2b949a748955b5a67e6d93e7f736c1c)), refs [#3268](https://github.com/epiphany40223/parishkit/issues/3268)
* **stewardship:** make the page and email editor's tools work ([f84eaef](https://github.com/epiphany40223/parishkit/commit/f84eaef23bf8a6743b7c0616345b7c94e7e311e7))
* **stewardship:** order report email blocks with a Position menu ([4acdb82](https://github.com/epiphany40223/parishkit/commit/4acdb8249b702d2f13f627c5e85e5e53719428ec))
* **stewardship:** put Help on Admin pages and retire their About panels ([de06c85](https://github.com/epiphany40223/parishkit/commit/de06c854a1994cfe2ea1cecde150dfc6e7b95aa3))
* **stewardship:** show the Family's Registration date ([4fb77c4](https://github.com/epiphany40223/parishkit/commit/4fb77c4987a30ac6a5a03df0cd62035215b9a29a)), refs [#3306](https://github.com/epiphany40223/parishkit/issues/3306)
* **stewardship:** show the installed version and updates on Home ([0141aa2](https://github.com/epiphany40223/parishkit/commit/0141aa281f76abdce52b34ef1712003ab9f3aeaa))
* **stewardship:** show what Families will see on Share options ([2b8c012](https://github.com/epiphany40223/parishkit/commit/2b8c012d8500d945772219807bfe222b5ca0562c)), refs [#2995](https://github.com/epiphany40223/parishkit/issues/2995)
* **stewardship:** warn when a recorded site fails over HTTPS ([7ca09fa](https://github.com/epiphany40223/parishkit/commit/7ca09fa09935701eafd61d1089ea7ea501060e0c))
* **sync:** let a call run a held file, with cosign's three checks ([c5abc79](https://github.com/epiphany40223/parishkit/commit/c5abc79152dd0fe0a9c4369eac38ad4ddfa45bc0))
* **ui:** add shared drag to reorder for lists ([4c28142](https://github.com/epiphany40223/parishkit/commit/4c28142d25d3cd4f48e69894e4da8f0e4e9e410f)), refs [#2995](https://github.com/epiphany40223/parishkit/issues/2995)
* **ui:** keep a table's row actions in view on a phone ([f5cf037](https://github.com/epiphany40223/parishkit/commit/f5cf037f4a15671a9cef76a2001a0c3d60116616)), refs [#3277](https://github.com/epiphany40223/parishkit/issues/3277)
* **ui:** let a drag to reorder list hold a row last ([e3be4ae](https://github.com/epiphany40223/parishkit/commit/e3be4aef36d82cefb4c0e4165a5ca34bf17c45f2)), refs [#3279](https://github.com/epiphany40223/parishkit/issues/3279)
* **ui:** put each sidebar menu group in its own box ([d0e34ff](https://github.com/epiphany40223/parishkit/commit/d0e34ffff7bef48719ac9b14ff4294700ad968c9)), refs [#3263](https://github.com/epiphany40223/parishkit/issues/3263)


### Bug Fixes

* **stewardship:** fit Admin tables, tabs and filters at 1366 and 320 px ([a5bbfd6](https://github.com/epiphany40223/parishkit/commit/a5bbfd62b013e97377658a024f8d61888a3bc9cd))
* **stewardship:** keep backups out of an upgrade's offline step ([056ae19](https://github.com/epiphany40223/parishkit/commit/056ae19975c38cec8b509633f806b52766a9144b)), refs [#3622](https://github.com/epiphany40223/parishkit/issues/3622)
* **stewardship:** let pk-admin help print the help centre's topics ([83a848d](https://github.com/epiphany40223/parishkit/commit/83a848d0ec2d52a8771a0a267136a97d869f0892)), refs [#3805](https://github.com/epiphany40223/parishkit/issues/3805)
* **stewardship:** make pk-admin ask for --yes before risky forms ([750e728](https://github.com/epiphany40223/parishkit/commit/750e728e81f972dab310d73ad3103d9eb0fd206a)), refs [#3762](https://github.com/epiphany40223/parishkit/issues/3762)
* **stewardship:** make pk-admin's answers match what happened ([a583926](https://github.com/epiphany40223/parishkit/commit/a583926de70c618ea93f645fd4cf9a40818b1a4b)), refs [#3754](https://github.com/epiphany40223/parishkit/issues/3754)
* **stewardship:** make the updater's ways back clear and safe ([bdce41d](https://github.com/epiphany40223/parishkit/commit/bdce41de80fc6b8930f58352b4d6e146cec38e4b))
* **stewardship:** raise no failure alert for a deliberate rollback ([00e6212](https://github.com/epiphany40223/parishkit/commit/00e62128cb917747061d5b1ff87c345a8a026ff7))
* **stewardship:** refuse a parameter that a page ignores in pk-admin ([e4f0c0a](https://github.com/epiphany40223/parishkit/commit/e4f0c0a782b9214874fb446bd8698096ae174e8b)), refs [#3805](https://github.com/epiphany40223/parishkit/issues/3805)
* **stewardship:** refuse unknown names and print help in pk-admin ([e52ffe2](https://github.com/epiphany40223/parishkit/commit/e52ffe28fa1a69b5d7b0b0537eab149fafc4e936))
* **sync:** refuse deep JSON on every Python, not only 3.12 ([eee7d0f](https://github.com/epiphany40223/parishkit/commit/eee7d0f2be4ddbd0aaf44e478f527c07c2114ba7)), refs [#3537](https://github.com/epiphany40223/parishkit/issues/3537)
* **ui:** fade a tab row's end while more tabs follow ([852fdae](https://github.com/epiphany40223/parishkit/commit/852fdaeb47e627864160d0f04b25c5c259799679))
* **ui:** make unavailable fields look unavailable in dark ([c43ec0c](https://github.com/epiphany40223/parishkit/commit/c43ec0cb6e3a00f6ea9210518b6b7f7c95002581))
* **ui:** reopen the Help panel at the new page's own topic ([5bbaee2](https://github.com/epiphany40223/parishkit/commit/5bbaee2fefb75c4b2b13d61c7fa51583e31da4fe)), refs [#3196](https://github.com/epiphany40223/parishkit/issues/3196)

## 0.0.0

Nothing was released before the first entry above, which lists only what
changed after 2026-12-15. ParishKit Sync is the web portal that runs a
parish's synchronizations from ParishSoft: its
[specification](../specs/sync/spec.md) describes it.
