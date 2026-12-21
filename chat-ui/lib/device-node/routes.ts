/**
 * Paths of the phone-device pages. They have their own identity (a device key),
 * so the chat login guard and everything that sends the user's token skip them.
 */

export function isDevicePath(pathname: string | null | undefined): boolean {
  return pathname === "/device" || pathname === "/devices/pair";
}
