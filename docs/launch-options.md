# Per-game launch options

For a new PC game, expand **Show launch options** in the install dialog.
For an installed game, open **Manage Install → Launch Options** and
click **Apply changes** after editing. Start the game again to use the new settings.
A running game keeps the options it started with.

The settings belong to the game. VaultPlay saves the differences from the
defaults, so other games keep their current configuration. New options are
off by default. **Reset Launch Options** prepares the defaults in the form.
Close without applying to discard that change.

## Choosing options

| Goal | What to try |
| --- | --- |
| Cap frame rate | Enable **Limit frame rate** and choose the FPS. VaultPlay supplies the limit to DXVK and VKD3D-Proton. |
| Investigate stutter | Enable **DXVK HUD** and select **Frame times** and **Shader activity**. The HUD also offers VRAM and GPU details. Choose MangoHud instead if you prefer its overlay. |
| Troubleshoot graphics | For DirectX 12, try **Disable DirectX ray tracing**. For older games, Proton also offers Direct3D 8 through DXVK, Direct3D 10 and 11 opt-outs and a shorter OpenGL extension list. |
| Investigate a Proton crash | Enable **Write a Proton debug log**, reproduce the issue, then turn logging off. Logs can be large and contain personal paths. |
| Test a compatibility workaround | Try one of **Disable NTSync**, **Disable NVIDIA NVAPI**, **Report NVIDIA as AMD** or **Delay memory release** at a time. Revert changes that do not help. |
| Pass game-specific arguments | In **Engine Arguments**, choose Unity, Unreal Engine, Source or CryEngine if you know the engine. Select only flags supported by the specific game. |
| Choose DLLs in plain Wine | The Wine preferences tell Wine to try native libraries first. Install the libraries separately in that prefix. |

**Enable Xalia gamepad controls** requests gamepad navigation in supported
interfaces. [Valve's Proton options](https://github.com/ValveSoftware/Proton#runtime-config-options)
describe runner-specific options.

Hover over disabled GPU controls for the reason. VaultPlay probes Linux display
controllers using lspci or sysfs. When it can confirm missing hardware it also
omits those switches from rebuilt launch commands, preserving the stored
preferences. Unknown hardware stays selectable. This check cannot establish
support for every GPU feature, driver, game or manually entered variable.

The selected runner determines which controls are available. A particular
game or runner version can ignore an unsupported option. Disabling a
required graphics API can prevent a game from starting. Reopen **Manage
Install** and uncheck the option to undo it.

## Advanced fields

**Environment Variables** takes space-separated assignments such as
`DXVK_LOG_LEVEL=warn EXAMPLE="two words"`. An explicit variable replaces the
entire generated value of that variable, including checkbox-generated
`DXVK_CONFIG` or `DXVK_HUD` settings.

**Launch Arguments** takes arguments such as `-windowed --profile="Player One"`.
VaultPlay quotes each parsed argument when it builds the command. Leave out
Steam's `%command%` placeholder. Keep passwords and tokens out of both fields
because the launcher and exported library can contain these values.

## Upstream references

Runner options are documented by [Proton](https://github.com/ValveSoftware/Proton#runtime-config-options)
and [Wine](https://manpages.debian.org/unstable/wine/wine.1.en.html#ENVIRONMENT_VARIABLES).
For graphics controls see the [DXVK HUD](https://github.com/doitsujin/dxvk#hud),
[DXVK configuration](https://github.com/doitsujin/dxvk/blob/master/dxvk.conf)
and [VKD3D-Proton](https://github.com/HansKristian-Work/vkd3d-proton#environment-variables).
