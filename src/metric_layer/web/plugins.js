// Every Part 11 web module, imported once by ml.js (contract Part 11, W-2). Each
// registers its pages, overlays, cells and controls when it is imported, so a
// track adds to the page by filling its own module, never by editing ml.js or
// shell.js. New in F0-seams-11, then frozen: a module that isn't here can't add
// itself.

import "./jobs.js";
import "./exports.js";
import "./overlays/compare.js";
import "./overlays/band.js";
import "./overlays/target.js";
import "./cells/change.js";
import "./cells/band.js";
import "./cells/attainment.js";
import "./cells/gap.js";
import "./cells/target.js";
import "./filters/index.js";
import "./explore-advanced.js";
import "./metrics/index.js";
import "./pages/relationships.js";
import "./pages/warehouse.js";
import "./react/index.js";
