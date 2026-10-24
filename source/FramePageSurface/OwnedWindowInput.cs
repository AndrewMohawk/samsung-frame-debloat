using System;
using System.Collections.Generic;
using Tizen.NUI;
using Tizen.TV.FLUX;

#pragma warning disable CS0618 // Deployed FLUX key routing is bound to Window.Instance.

namespace Frame.PageSurface;

internal sealed class OwnedWindowInput : IDisposable
{
    private static readonly string[] KeyNames =
    {
        "Left",
        "Right",
        "Up",
        "Down",
        "Return",
        "KP_Enter",
        "XF86Back"
    };

    private bool grabbed;
    private bool disposed;

    internal bool ActivateAndGrab()
    {
        if (disposed) return false;
        Release();

        Window window = Window.Instance;
        if (window == null) return false;

        try
        {
            window.SetAcceptFocus(true);
            window.Activate();
            window.GrabKeyList(BuildKeyList());
            grabbed = true;
            return true;
        }
        catch
        {
            // GrabKeyList can fail after partially preparing the native list.
            // Always attempt the exact inverse list before failing closed.
            TryUngrab(window);
            grabbed = false;
            return false;
        }
    }

    internal void Release()
    {
        if (!grabbed) return;
        Window window = Window.Instance;
        try
        {
            if (window != null) window.UnGrabKeyList(BuildKeyList());
        }
        catch
        {
        }
        finally
        {
            grabbed = false;
        }
    }

    public void Dispose()
    {
        if (disposed) return;
        Release();
        disposed = true;
    }

    private static void TryUngrab(Window window)
    {
        try
        {
            window.UnGrabKeyList(BuildKeyList());
        }
        catch
        {
        }
    }

    private static List<KeyValuePair<string, TVKeyGrabModes>> BuildKeyList()
    {
        var result = new List<KeyValuePair<string, TVKeyGrabModes>>(KeyNames.Length);
        for (int i = 0; i < KeyNames.Length; i++)
        {
            result.Add(new KeyValuePair<string, TVKeyGrabModes>(
                KeyNames[i], TVKeyGrabModes.OverrideExclusive));
        }
        return result;
    }
}

#pragma warning restore CS0618
