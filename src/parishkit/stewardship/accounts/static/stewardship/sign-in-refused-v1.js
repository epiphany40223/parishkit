"use strict";

// A refused sign-in's page stands at Google's callback address, whose one-use
// code is spent. Loading that address again (Reload, or a phone waking a tab)
// would count as a failed sign-in of the whole network (#4017). Put the
// sign-in page's address there instead: the page stays as it is, and a reload
// opens the sign-in page. The busy page doesn't load this: its code still works.
history.replaceState(null, "", "/admin/login");
