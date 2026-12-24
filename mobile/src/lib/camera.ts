// The camera's permission, asked for in one place. Once a person has said
// no for good the system never asks again, so a button that only returned
// would do nothing on every tap from then on.
import * as ImagePicker from "expo-image-picker";
import { Alert, Linking } from "react-native";

/** Whether the camera may be opened, asking when the system still will.
 *  A no is said here, with the way to the phone's settings when that is
 *  the only place left to change it. */
export async function cameraAllowed(): Promise<boolean> {
  const perm = await ImagePicker.requestCameraPermissionsAsync();
  if (perm.granted) return true;
  const said = "Allow the camera in your phone's settings, or choose a "
    + "photo you already have.";
  if (perm.canAskAgain) Alert.alert("Camera access is off", said);
  else Alert.alert("Camera access is off", said, [
    { text: "Not now", style: "cancel" },
    { text: "Open settings", onPress: () => { void Linking.openSettings(); } },
  ]);
  return false;
}
