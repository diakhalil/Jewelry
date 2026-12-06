const router = require("express").Router();
const {
  createAccessory,
  previewAccessory,
  cancelAccessory,
} = require("../controllers/accessoryInstanceController");

// Read-only preview; creates no accessory and reserves no inventory.
router.post("/preview", previewAccessory);

// create accessory instance
router.post("/", createAccessory);

// cancel accessory reservation (release qty back)
router.post("/:accessoryID/cancel", cancelAccessory);

module.exports = router;
