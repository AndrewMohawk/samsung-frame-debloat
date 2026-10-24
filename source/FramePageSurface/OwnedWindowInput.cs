using System;
using System.Collections.Generic;
using Tizen.NUI;
using Tizen.TV.FLUX;

#pragma warning disable CS0618 // Deployed FLUX key routing is bound to Window.Instance.

namespace Frame.PageSurface;

internal sealed class OwnedWindowInput : IDisposable
{
    // FLUX requires a mutable List, but this cached key definition is never changed.
    private static readonly List<KeyValuePair<string, TVKeyGrabModes>> RemoteKeys = new()
    {
        new KeyValuePair<string, TVKeyGrabModes>("Left", TVKeyGrabModes.OverrideExclusive),
        new KeyValuePair<string, TVKeyGrabModes>("Right", TVKeyGrabModes.OverrideExclusive),
        new KeyValuePair<string, TVKeyGrabModes>("Up", TVKeyGrabModes.OverrideExclusive),
        new KeyValuePair<string, TVKeyGrabModes>("Down", TVKeyGrabModes.OverrideExclusive),
        new KeyValuePair<string, TVKeyGrabModes>("Return", TVKeyGrabModes.OverrideExclusive),
        new KeyValuePair<string, TVKeyGrabModes>("KP_Enter", TVKeyGrabModes.OverrideExclusive),
        new KeyValuePair<string, TVKeyGrabModes>("XF86Back", TVKeyGrabModes.OverrideExclusive)
    };

    private bool grabbed;
    private Window grabbedWindow;
    private bool disposed;

    internal bool ActivateAndGrab()
    {
        if (disposed) return false;

        Window window = Window.Instance;
        bool reuseGrab = grabbed && ReferenceEquals(grabbedWindow, window);
        if (!reuseGrab) Release();
        if (window == null) return false;

        try
        {
            window.SetAcceptFocus(true);
            window.Activate();
            if (!reuseGrab)
            {
                window.GrabKeyList(RemoteKeys);
                grabbedWindow = window;
                grabbed = true;
            }
            return true;
        }
        catch
        {
            // GrabKeyList can fail after partially preparing the native list.
            // Always attempt the exact inverse list before failing closed.
            TryUngrab(window);
            grabbed = false;
            grabbedWindow = null;
            return false;
        }
    }

    internal void Release()
    {
        if (!grabbed) return;
        Window window = grabbedWindow;
        try
        {
            if (window != null) window.UnGrabKeyList(RemoteKeys);
        }
        catch
        {
        }
        finally
        {
            grabbed = false;
            grabbedWindow = null;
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
            window.UnGrabKeyList(RemoteKeys);
        }
        catch
        {
        }
    }
}

#pragma warning restore CS0618
