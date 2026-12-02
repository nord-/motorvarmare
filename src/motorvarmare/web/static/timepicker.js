// Loads the vendored time picker (an ES module) and exposes it to the classic scripts as
// globalThis.VanillaTimepicker. Load it with type="module" before bookbox.js: module and
// defer scripts run in document order.
import { Timepicker } from "./vendor/vanilla-js-timepicker-0.2.2/timepicker.esm.js";

globalThis.VanillaTimepicker = Timepicker;
