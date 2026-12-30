// The Relationships page (contract Part 11, D15), track PD6. plugins.js imports this module
// once; it adds itself through the page's registries and edits nothing else:
//
//   /relationships       a tab of Metrics: the map of semantic models and their links, with
//                        Link two tables, Add a table, Expose dimensions and Remove
//                        (../relationships/page.js)
//   a metric's page      a Joins card: what the metric's semantic model joins
//   a model's page       a Joins card: its links out and in, column to column
//
// In ml dev's own frame the same address is the Overview tab of Developers: where the project begins, from raw
// data to dashboards (../lineage/page.js), with the page above one quiet link away, at
// /relationships?edit=1. A host's frame draws it that way too once the host turns the feature
// `data` on (./data.js's inData), and its bar then has Developers (ml.js).
//
// A page registered with nav: {parent: "/relationships"} is a tab beside the map (Part 12's
// Generate). On such a page the shell's own row reads "Relationships | Generate" (ml.js
// takes the page's parent as its section), not Metrics' tabs, so the page draws this page's
// row itself, Map first: relationshipTabs(view, its own path), exported here.

import { registerModelSection } from "../models/page.js";
import { registerMetricSection, registerPage } from "../registry.js";
import { joinsMetricSection, joinsModelSection } from "../relationships/joins.js";
import { relationshipTabs, renderRelationships } from "../relationships/page.js";
import { renderLineage } from "../lineage/page.js";
import { inData } from "./data.js";

export { relationshipTabs };

registerPage({ path: "/relationships", title: "Relationships", nav: { parent: "/metrics", label: "Relationships" }, action: "explore", names: ["focus", "table", "edit"],
  render: (main, view) => (inData(view) && !view.route.query.get("edit") ? renderLineage(main, view) : renderRelationships(main, view)) });
registerMetricSection("joins", joinsMetricSection);
registerModelSection("joins", joinsModelSection);
