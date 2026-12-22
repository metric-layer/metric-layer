// The catalog on the page (Part 11's D25; Part 12's NEW-5 and NEW-14), track PD5+. plugins.js
// imports this module once; it adds itself through the page's registries and edits nothing
// else:
//
//   the Metrics list     search.js, with facets.js, featured.js, tiles.js and categories.js
//   a metric's page      describe.js: the About, Related, Used by and Example cards, and the
//                        Certified badge and the star beside the title
//   the Models page      ../models/page.js: /models and /models/{name}, a tab of Metrics
//
// picker.js, the product's one metric picker, registers nothing: the modules that need it
// import metricPicker from it. Other tracks add sections to a model's page with
// registerModelSection (../models/page.js).

import { registerMetricBadge, registerMetricSection, registerMetricsList, registerPage } from "../registry.js";
import { renderModelsPage } from "../models/page.js";
import { certifiedBadge, describeSection, featuredBadge } from "./describe.js";
import { renderMetricsList } from "./search.js";

export { registerModelSection } from "../models/page.js";
export { metricPicker } from "./picker.js";

registerMetricsList(renderMetricsList);
registerMetricSection("describe", describeSection);
registerMetricBadge("certified", certifiedBadge);
registerMetricBadge("featured", featuredBadge);
registerPage({ path: "/models", title: "Models", nav: { parent: "/metrics", label: "Models" }, action: "explore", render: renderModelsPage });
