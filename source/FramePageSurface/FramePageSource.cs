using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using Tizen.Applications;
using Tizen.NUI;
using Tizen.NUI.BaseComponents;
using Tizen.TV.FLUX;
using Tizen.TV.FLUX.Component;
using Tizen.TV.Service.ViewPlugin.Page;

// Version 22 intentionally supersedes the stock ViewPluginPages version 21
// registration for TabMediaLayer while leaving every other page registration stock.
namespace Tizen.TV.Service.ViewPlugin.Page
{
    public sealed class Factory : IViewPluginFactory
    {
        public bool GetViewPlugin(ref ViewPluginPageVersionManager versions) =>
            versions.Add(Frame.PageSurface.OwnedTabMediaPage.ClassId,
                new ViewPluginAgent(new DelegateFork(Frame.PageSurface.OwnedTabMediaPage.Alloc), 22),
                "Source-owned TabMediaLayer shell; stock model/view implementation retained");
    }
}

namespace Frame.PageSurface
{
public sealed class OwnedTabMediaPage : ViewPluginPageBase
{
    public const string ClassId = "TabMediaLayer";
    private bool observing;

    public OwnedTabMediaPage(string instanceId) : base(ClassId, instanceId) { }

    public static ViewPluginPageBase Alloc(string instanceId) =>
        new OwnedTabMediaPage(instanceId);

    public override void Create(FluxView host, Tile root)
    {
        base.Create(host, root);
        CreateViewModel(root);
        CreateView(host);
    }

    public override void CreateViewModel(Tile root)
    {
        var model = NewPageModel.GetInstance();
        var vm = new MultiViewModel(model, usingTab: true);
        ViewModel = vm;
        vm.SetRoot(root);
        model.AddObserver(vm);
        observing = true;
    }

    public override void CreateView(FluxView host)
    {
        var view = new OwnedTabMediaView((MultiViewModel)ViewModel);
        view.CreateViews(host);
        MainView = view;
    }

    public override void Start()
    {
        SetObserving(true);
        base.Start();
    }

    public override void Stop(bool keepVm)
    {
        SetObserving(false);
        base.Stop(keepVm);
    }

    public override void Update(Tile tile)
    {
        base.Update(tile);
        if (MainView is OwnedTabMediaView owned)
            owned.InvalidateNativeContent();
    }

    public override void Destroy()
    {
        SetObserving(false);
        base.Destroy();
    }

    private void SetObserving(bool value)
    {
        if (ViewModel is not IModelObserver observer || observing == value)
            return;

        var model = NewPageModel.GetInstance();
        if (value) model.AddObserver(observer);
        else model.RemoveObserver(observer);
        observing = value;
    }
}

public sealed class OwnedTabMediaView : PageViewBase
{
    private readonly MultiViewModel nativeVm;
    private FrameRendererSurface surface;
    private TabMediaView fallbackView;
    private Layout hostLayout;
    private readonly OwnedWindowInput ownedInput = new OwnedWindowInput();
    private Tizen.NUI.Timer focusRetryTimer;
    private int focusRetryCount;
    private bool nativeVmStarted;
    private bool keepNativeVm;
    private bool pageFocused;
    private bool pageLoadingCompleted;
    private bool surfaceVisible;
    private bool nativeContentDirty = true;
    private bool destroyed;

    public OwnedTabMediaView(MultiViewModel vm)
    {
        nativeVm = vm ?? throw new ArgumentNullException(nameof(vm));
        vm.TabDataReset += OnTabDataReset;
        CurrentState.WindowFocusChanged += OnWindowFocusChanged;
    }

    public override void CreateViews(object parent)
    {
        hostLayout = parent as Layout;
        try
        {
            surface = FrameRendererSurface.Attach(hostLayout, nativeVm);
            if (surface != null)
            {
                surface.LiveTvRequested += LaunchLiveTv;
                surface.StockNavigationRequested += ExitToStockNavigation;
                surface.BackRequested += ExitToStockNavigation;
            }
        }
        catch
        {
            surface?.Dispose();
            surface = null;
        }
        if (surface == null) ActivateFallback(parent);
    }

    public override void Start()
    {
        if (destroyed) return;
        if (fallbackView != null)
        {
            fallbackView.Start();
            return;
        }

        if (!nativeVmStarted)
        {
            nativeVm.AddObserver(this);
            nativeVm.Start();
            nativeVmStarted = true;
        }
        nativeVm.CreateViewModel();
        nativeVm.Reset();
        nativeContentDirty = true;
    }

    public override void Stop(bool keepVM)
    {
        if (destroyed) return;
        if (fallbackView != null)
        {
            fallbackView.Stop(keepVM);
            return;
        }

        keepNativeVm = keepVM;
        if (!nativeVmStarted) return;
        nativeVm.Stop();
        nativeVm.RemoveObserver(this);
        nativeVmStarted = false;
    }

    public override void OnShow(bool withAnimation)
    {
        if (destroyed) return;
        if (fallbackView != null)
        {
            fallbackView.OnShow(withAnimation);
            return;
        }
        if (surface == null) return;
        if (surfaceVisible)
        {
            pageFocused = true;
            FocusVisibleSurface();
            return;
        }
        if (nativeContentDirty)
        {
            surface.RefreshNativeContent(nativeVm);
            nativeContentDirty = false;
        }
        if (!ownedInput.ActivateAndGrab())
        {
            SwitchToFallback(withAnimation);
            return;
        }
        if (surface.Show())
        {
            surfaceVisible = true;
            pageFocused = true;
            CompletePageLoadingOnce();
            StartFocusRetry();
        }
        else
        {
            surfaceVisible = false;
            pageFocused = false;
            surface.Hide();
            ownedInput.Release();
            SwitchToFallback(withAnimation);
        }
    }

    public override void OnHide()
    {
        if (destroyed) return;
        if (fallbackView != null)
        {
            fallbackView.OnHide();
            return;
        }
        surfaceVisible = false;
        pageFocused = false;
        nativeContentDirty = true;
        CancelFocusRetry();
        ownedInput.Release();
        surface?.Hide();
    }

    public override void OnDestroy()
    {
        if (destroyed) return;
        destroyed = true;
        surfaceVisible = false;
        pageFocused = false;
        CancelFocusRetry();
        nativeVm.TabDataReset -= OnTabDataReset;
        CurrentState.WindowFocusChanged -= OnWindowFocusChanged;
        if (fallbackView != null)
        {
            try { fallbackView.Stop(keepVM: false); } catch { }
            try { fallbackView.OnDestroy(); } catch { }
            fallbackView = null;
            ownedInput.Dispose();
            hostLayout = null;
            return;
        }

        if (nativeVmStarted)
        {
            try { nativeVm.Stop(); } catch { }
            try { nativeVm.RemoveObserver(this); } catch { }
            nativeVmStarted = false;
        }
        DetachSurface();
        ownedInput.Dispose();
        hostLayout = null;
        if (!keepNativeVm)
        {
            try { nativeVm.RemoveViewModel(); } catch { }
        }
        try { nativeVm.Destroy(); } catch { }
    }

    public override void OnNotify(PageViewModelEventArgs args)
    {
        if (destroyed) return;
        if (fallbackView != null)
        {
            fallbackView.OnNotify(args);
            return;
        }
        RefreshOrInvalidateNativeContent();
    }

    public override void OnFocusTransition(
        FocusState oldFocus,
        FocusState newFocus,
        bool animate)
    {
        if (fallbackView != null)
        {
            fallbackView.OnFocusTransition(oldFocus, newFocus, animate);
            return;
        }
        if (newFocus != null &&
            newFocus.Type == FocusType.Page)
        {
            pageFocused = true;
            if (surfaceVisible) FocusVisibleSurface();
        }
        else
        {
            pageFocused = false;
            CancelFocusRetry();
            ownedInput.Release();
            surface?.ReleaseFocusVisuals();
        }
    }

    public override Tile GetFocusedTile() =>
        fallbackView?.GetFocusedTile();

    public override bool SetFocus(bool defaultFocus, Tile current, bool withAnimation)
    {
        if (fallbackView != null)
            return fallbackView.SetFocus(defaultFocus, current, withAnimation);
        if (destroyed || surface == null || !surfaceVisible) return false;
        pageFocused = true;
        return FocusVisibleSurface();
    }

    public override void OnStateChanged(
        string state,
        object param1,
        object param2 = null)
    {
        fallbackView?.OnStateChanged(state, param1, param2);
    }

    private void OnTabDataReset()
    {
        if (destroyed) return;
        RefreshOrInvalidateNativeContent();
    }

    public void InvalidateNativeContent()
    {
        if (destroyed || fallbackView != null) return;
        RefreshOrInvalidateNativeContent();
    }

    private void RefreshOrInvalidateNativeContent()
    {
        nativeContentDirty = true;
        if (!surfaceVisible || surface == null) return;
        surface.RefreshNativeContent(nativeVm);
        nativeContentDirty = false;
    }

    private static void LaunchLiveTv()
    {
        try
        {
            var control = new AppControl
            {
                ApplicationId = "org.tizen.tv-viewer"
            };
            AppControl.SendLaunchRequest(control, null);
        }
        catch
        {
            // The stock launch path can be rejected during a source transition.
            // Selection remains owned and no alternate or synthetic action runs.
        }
    }

    private void ExitToStockNavigation()
    {
        pageFocused = false;
        CancelFocusRetry();
        ownedInput.Release();
        surface?.ReleaseFocusVisuals();
        TransferFocusToSidebar();
    }

    public FrameRendererSurface InteractiveSurface => surface;

    public void ApplyTheme(ScaffoldTheme theme)
    {
        surface?.ApplyTheme(theme);
    }

    private void StartFocusRetry()
    {
        CancelFocusRetry();
        focusRetryCount = 0;
        try
        {
            focusRetryTimer = new Tizen.NUI.Timer(250u);
            focusRetryTimer.Tick += OnFocusRetryTimerTick;
            focusRetryTimer.Start();
        }
        catch
        {
            CancelFocusRetry();
        }
    }

    private bool OnFocusRetryTimerTick(object sender, Tizen.NUI.Timer.TickEventArgs args)
    {
        FrameRendererSurface currentSurface = surface;
        if (destroyed || !surfaceVisible || !pageFocused || currentSurface == null)
        {
            CancelFocusRetry();
            return false;
        }
        if (currentSurface.OwnsCurrentFocus || currentSurface.TakeFocus())
        {
            CancelFocusRetry();
            return false;
        }
        focusRetryCount++;
        if (focusRetryCount < 3) return true;
        CancelFocusRetry();
        ownedInput.Release();
        currentSurface.ReleaseFocusVisuals();
        pageFocused = false;
        TransferFocusToSidebar();
        return false;
    }

    private void CancelFocusRetry()
    {
        Tizen.NUI.Timer timer = focusRetryTimer;
        focusRetryCount = 0;
        if (timer == null) return;
        focusRetryTimer = null;
        try { timer.Stop(); } catch { }
        try { timer.Tick -= OnFocusRetryTimerTick; } catch { }
        try { ((BaseHandle)timer).Dispose(); } catch { }
    }

    private void ActivateFallback(object parent)
    {
        if (fallbackView != null) return;
        TabMediaView candidate = null;
        try
        {
            candidate = new TabMediaView(nativeVm);
            candidate.CreateViews(parent);
            fallbackView = candidate;
        }
        catch
        {
            try { candidate?.Stop(keepVM: false); } catch { }
            try { candidate?.OnDestroy(); } catch { }
            fallbackView = null;
        }
    }

    private void SwitchToFallback(bool withAnimation)
    {
        bool wasStarted = nativeVmStarted;
        if (nativeVmStarted)
        {
            try { nativeVm.Stop(); } catch { }
            try { nativeVm.RemoveObserver(this); } catch { }
            nativeVmStarted = false;
        }
        surfaceVisible = false;
        pageFocused = false;
        ownedInput.Release();
        DetachSurface();
        ActivateFallback(hostLayout);
        if (fallbackView == null)
        {
            TransferFocusToSidebar();
            return;
        }
        if (wasStarted) fallbackView.Start();
        fallbackView.OnShow(withAnimation);
    }

    private bool FocusVisibleSurface()
    {
        if (destroyed || !surfaceVisible || !pageFocused || surface == null)
            return false;
        if (!ownedInput.ActivateAndGrab())
        {
            pageFocused = false;
            TransferFocusToSidebar();
            return false;
        }
        if (surface.TakeFocus())
        {
            StartFocusRetry();
            return true;
        }
        ownedInput.Release();
        pageFocused = false;
        surface.ReleaseFocusVisuals();
        TransferFocusToSidebar();
        return false;
    }

    private void TransferFocusToSidebar()
    {
        bool transferred = false;
        try
        {
            transferred = ViewEventHandler.GetInstance().SendViewEvent(
                ViewEvent.FocusToSideBar, null);
        }
        catch
        {
        }
        if (!transferred) surface?.RestoreExternalFocus();
    }

    private void CompletePageLoadingOnce()
    {
        if (pageLoadingCompleted) return;
        pageLoadingCompleted = true;
        try
        {
            ViewEventHandler.GetInstance().SendViewEvent(
                ViewEvent.OnStateChanged, "DPI06Finished");
        }
        catch
        {
        }
        try { CurrentState.PageLoadingCompletedInvoke(); } catch { }
    }

    private void OnWindowFocusChanged(bool focused)
    {
        if (destroyed || fallbackView != null) return;
        if (!focused)
        {
            CancelFocusRetry();
            ownedInput.Release();
            surface?.ReleaseFocusVisuals();
            return;
        }
        if (pageFocused && surfaceVisible) FocusVisibleSurface();
    }

    private void DetachSurface()
    {
        if (surface == null) return;
        surface.LiveTvRequested -= LaunchLiveTv;
        surface.StockNavigationRequested -= ExitToStockNavigation;
        surface.BackRequested -= ExitToStockNavigation;
        try { surface.Dispose(); }
        catch { }
        finally
        {
            surface = null;
        }
    }
}

public enum ScaffoldTheme
{
    Gallery,
    Cinema,
    Launcher
}

// Source-owned 1920x1080 interactive layout. Stock CompCSFS actions are
// retained as renderer-free IPC bindings; every visible card is NUI-owned.
public sealed class FrameRendererSurface : IDisposable
{
    private sealed class FocusItem
    {
        internal readonly View View;
        internal readonly string Id;
        internal readonly float X;
        internal readonly float Y;
        internal readonly float Width;
        internal readonly float Height;
        internal readonly bool IsApp;
        internal readonly bool IsContinueWatching;
        internal readonly bool IsLiveTv;
        internal readonly int Ordinal;
        internal bool Available;

        internal FocusItem(View view, string id, float x, float y, float width, float height,
            bool isApp, bool isContinueWatching, bool isLiveTv, int ordinal)
        {
            View = view;
            Id = id;
            X = x;
            Y = y;
            Width = width;
            Height = height;
            IsApp = isApp;
            IsContinueWatching = isContinueWatching;
            IsLiveTv = isLiveTv;
            Ordinal = ordinal;
            Available = isLiveTv || (!isApp && !isContinueWatching);
        }
    }

    private sealed class ContinueWatchingCard
    {
        internal readonly Layout Root;
        private readonly ImageView artwork;
        private readonly TextBox title;
        private readonly TextBox provider;
        private readonly TextBox context;
        private readonly TextBox remaining;
        private readonly View progressFill;
        private readonly float progressWidth;
        private readonly bool launcherStyle;
        private string appliedTitle;
        private string appliedProvider;
        private string appliedContext;
        private string appliedRemaining;
        private float? appliedProgressWidth;
        private bool? appliedArtworkVisible;
        private bool? appliedRootVisible;

        internal ContinueWatchingCard(string name, float x, float y,
            float width, float height, float cornerRadius, bool cinemaStyle,
            bool launcherStyle = false)
        {
            this.launcherStyle = launcherStyle;
            title = null;
            provider = null;
            context = null;
            remaining = null;
            Root = NewLayout(name, x, y, width, height);
            View rootView = (View)Root;
            rootView.ClippingMode = ClippingModeType.ClipToBoundingBox;
            rootView.CornerRadius = new Vector4(
                cornerRadius, cornerRadius, cornerRadius, cornerRadius);
            rootView.CornerRadiusPolicy = VisualTransformPolicyType.Absolute;
            rootView.Focusable = true;
            rootView.BackgroundColor = new Color(
                launcherStyle ? 0.980f : (cinemaStyle ? 0.063f : 0.027f),
                launcherStyle ? 0.988f : (cinemaStyle ? 0.090f : 0.075f),
                launcherStyle ? 0.973f : (cinemaStyle ? 0.102f : 0.094f),
                launcherStyle ? 0.96f : 1f);
            float artworkX = launcherStyle ? 7f : 0f;
            float artworkY = launcherStyle ? 8f : 0f;
            float artworkWidth = launcherStyle ? 158f : width;
            float artworkHeight = launcherStyle ? 88f : height;
            artwork = DynamicImage(name + ".Artwork", artworkX, artworkY,
                artworkWidth, artworkHeight);
            artwork.FittingMode = FittingModeType.ScaleToFill;
            if (launcherStyle)
            {
                artwork.CornerRadius = new Vector4(11f, 11f, 11f, 11f);
                artwork.CornerRadiusPolicy = VisualTransformPolicyType.Absolute;
            }
            Add(Root, artwork);

            if (launcherStyle)
            {
                title = CinemaLabel(String.Empty, 190f, 11f, 390f, 32f,
                    21, PaperInk);
                context = CinemaLabel(String.Empty, 190f, 47f, 390f, 27f,
                    15, PaperSecondary);
                Add(Root, title);
                Add(Root, context);

                Add(Root, Plate(name + ".ProgressTrack", 610f, 49f,
                    500f, 7f, 0.843f, 0.875f, 0.859f, 1f, false));
                progressFill = Plate(name + ".ProgressFill", 610f, 49f,
                    0f, 7f, 0.086f, 0.533f, 0.475f, 1f, false);
                progressWidth = 500f;
                Add(Root, progressFill);

                provider = CinemaLabel(String.Empty, 1152f, 34f, 210f, 32f,
                    16, PaperSecondary);
                remaining = CinemaLabel(String.Empty, 1392f, 34f, 220f, 32f,
                    17, PaperInk, centered: true);
                Add(Root, provider);
                Add(Root, remaining);
            }
            else if (!cinemaStyle)
            {
                const float metadataHeight = 62f;
                Add(Root, Plate(name + ".MetadataScrim", 0f,
                    height - metadataHeight, width, metadataHeight,
                    0.015f, 0.022f, 0.027f, 0.82f, false));
                title = CinemaLabel(String.Empty, 12f,
                    height - metadataHeight + 3f,
                    width - 24f, 30f, 17, Ivory);
                provider = CinemaLabel(String.Empty, 12f,
                    height - metadataHeight + 31f, width - 24f, 24f,
                    13, SecondaryIvory);
                Add(Root, title);
                Add(Root, provider);
                Add(Root, Plate(name + ".ProgressTrack", 0f, height - 4f,
                    width, 4f, 0.72f, 0.69f, 0.66f, 0.34f, false));
                progressFill = Plate(name + ".ProgressFill", 0f, height - 4f,
                    0f, 4f, 0.78f, 0.545f, 0.337f, 1f, false);
                progressWidth = width;
                Add(Root, progressFill);
            }
            else
            {
                Add(Root, Plate(name + ".ProgressTrack", 0f, height - 4f,
                    width, 4f, 0.72f, 0.69f, 0.66f, 0.34f, false));
                progressFill = Plate(name + ".ProgressFill", 0f, height - 4f,
                    0f, 4f, 0.78f, 0.545f, 0.337f, 1f, false);
                progressWidth = width;
                Add(Root, progressFill);
            }
            rootView.Hide();
            appliedRootVisible = false;
        }

        internal void Update(ContinueWatchingPresentation presentation,
            bool available)
        {
            if (!available || presentation == null)
            {
                if (appliedRootVisible == false) return;
                SetResourceUrl(artwork, String.Empty);
                SetVisibilityIfChanged(artwork, false,
                    ref appliedArtworkVisible);
                SetTextIfChanged(title, String.Empty, ref appliedTitle);
                SetTextIfChanged(provider, String.Empty, ref appliedProvider);
                SetTextIfChanged(context, String.Empty, ref appliedContext);
                SetTextIfChanged(remaining, String.Empty, ref appliedRemaining);
                SetWidthIfChanged(progressFill, 0f, ref appliedProgressWidth);
                SetVisibilityIfChanged((View)Root, false,
                    ref appliedRootVisible);
                return;
            }

            string displayTitle = presentation.DisplayTitle;
            if (String.IsNullOrWhiteSpace(displayTitle))
                displayTitle = presentation.ProgramTitle;
            string titleText = String.IsNullOrWhiteSpace(displayTitle)
                ? "Continue Watching"
                : displayTitle;
            string providerText = String.IsNullOrWhiteSpace(presentation.AppName)
                ? "Continue Watching"
                : presentation.AppName;
            if (title != null && provider != null)
            {
                SetTextIfChanged(title, titleText, ref appliedTitle);
                SetTextIfChanged(provider, providerText, ref appliedProvider);
            }
            if (launcherStyle)
            {
                string detail = presentation.ProgramTitle;
                if (String.Equals(detail, displayTitle,
                    StringComparison.OrdinalIgnoreCase))
                    detail = String.Empty;
                string contextText = String.IsNullOrWhiteSpace(detail)
                    ? "Resume where you left off" : detail;
                string remainingText = presentation.DurationSeconds > 0
                    ? FormatRemaining(presentation.RemainingSeconds) + " left"
                    : "Ready";
                SetTextIfChanged(context, contextText, ref appliedContext);
                SetTextIfChanged(remaining, remainingText, ref appliedRemaining);
            }
            SetWidthIfChanged(progressFill,
                progressWidth * presentation.ProgressFraction,
                ref appliedProgressWidth);

            string artworkPath = String.IsNullOrWhiteSpace(presentation.ArtworkPath)
                ? String.Empty
                : presentation.ArtworkPath;
            SetResourceUrl(artwork, artworkPath);
            SetVisibilityIfChanged(artwork, artworkPath.Length != 0,
                ref appliedArtworkVisible);
            SetVisibilityIfChanged((View)Root, true, ref appliedRootVisible);
        }
    }

    private sealed class AppCard
    {
        internal readonly Layout Root;
        private readonly ImageView artwork;
        private bool? appliedArtworkVisible;
        private bool? appliedRootVisible;

        internal AppCard(string name, float x, float y,
            float width, float height, float cornerRadius,
            bool launcherStyle = false)
        {
            Root = NewLayout(name, x, y, width, height);
            View rootView = (View)Root;
            rootView.ClippingMode = ClippingModeType.ClipToBoundingBox;
            rootView.CornerRadius = new Vector4(
                cornerRadius, cornerRadius, cornerRadius, cornerRadius);
            rootView.CornerRadiusPolicy = VisualTransformPolicyType.Absolute;
            rootView.Focusable = true;
            rootView.BackgroundColor = new Color(
                launcherStyle ? 0.980f : 0.063f,
                launcherStyle ? 0.988f : 0.090f,
                launcherStyle ? 0.973f : 0.102f, 1f);
            float artworkSize = launcherStyle ? 96f : width;
            float artworkX = launcherStyle ? (width - artworkSize) / 2f : 0f;
            float artworkY = launcherStyle ? 16f : 0f;
            artwork = DynamicImage(name + ".Artwork", artworkX, artworkY,
                artworkSize, launcherStyle ? 96f : height);
            artwork.FittingMode = FittingModeType.ScaleToFill;
            if (launcherStyle)
            {
                artwork.CornerRadius = new Vector4(22f, 22f, 22f, 22f);
                artwork.CornerRadiusPolicy = VisualTransformPolicyType.Absolute;
            }
            Add(Root, artwork);
            rootView.Hide();
            appliedRootVisible = false;
        }

        internal void Update(
            NativeAppPresentation presentation,
            bool available,
            string fallbackArtworkPath = null)
        {
            if (!available)
            {
                if (appliedRootVisible == false) return;
                SetResourceUrl(artwork, String.Empty);
                SetVisibilityIfChanged(artwork, false,
                    ref appliedArtworkVisible);
                SetVisibilityIfChanged((View)Root, false,
                    ref appliedRootVisible);
                return;
            }

            string path = presentation?.ArtworkPath;
            if (String.IsNullOrWhiteSpace(path)) path = fallbackArtworkPath;
            if (String.IsNullOrWhiteSpace(path)) path = String.Empty;
            SetResourceUrl(artwork, path);
            SetVisibilityIfChanged(artwork, path.Length != 0,
                ref appliedArtworkVisible);
            SetVisibilityIfChanged((View)Root, true, ref appliedRootVisible);
        }
    }

    private sealed class CachedTextLabel
    {
        internal readonly TextBox View;
        private string appliedText;
        private bool appliedVisible;

        internal CachedTextLabel(TextBox view, string text, bool visible)
        {
            View = view;
            appliedText = text ?? String.Empty;
            appliedVisible = visible;
        }

        internal void Update(string text)
        {
            string value = text ?? String.Empty;
            if (!String.Equals(appliedText, value, StringComparison.Ordinal))
            {
                View.Text = value;
                appliedText = value;
            }

            bool visible = !String.IsNullOrWhiteSpace(value);
            if (appliedVisible == visible) return;
            if (visible) View.Show();
            else View.Hide();
            appliedVisible = visible;
        }
    }

    public const ScaffoldTheme DefaultTheme = ScaffoldTheme.Gallery;
    public const string GalleryArtworkPath =
        "/opt/usr/home/owner/apps_rw/com.samsung.tv.csfs/data/gallery-artwork.jpg";
    public const string LiveTvArtworkPath =
        "/opt/usr/home/owner/apps_rw/com.samsung.tv.csfs/data/live-tv.png";
    public const string ThemeSettingPath =
        "/opt/usr/home/owner/apps_rw/com.samsung.tv.csfs/data/frame-home-theme";
    public const string ThemeControlId = "Theme";
    private const int GalleryNativeAppCapacity = 5;
    private const int CinemaNativeAppCapacity = 9;
    private const int LauncherNativeAppCapacity = 9;
    private const int MaximumNativeAppCapacity = 9;
    private const int ContinueWatchingCapacity = 5;
    private static readonly Color Ivory =
        new Color(0.965f, 0.918f, 0.859f, 1f);
    private static readonly Color SecondaryIvory =
        new Color(0.847f, 0.812f, 0.765f, 1f);
    private static readonly Color Bronze =
        new Color(0.780f, 0.545f, 0.337f, 1f);
    private static readonly Color PaperInk =
        new Color(0.071f, 0.149f, 0.176f, 1f);
    private static readonly Color PaperSecondary =
        new Color(0.380f, 0.455f, 0.478f, 1f);
    private static readonly Color PaperTeal =
        new Color(0.086f, 0.533f, 0.475f, 1f);
    private static readonly Color PaperBlue =
        new Color(0.086f, 0.498f, 0.855f, 1f);

    public event Action<string> Selected;
    public event Action LiveTvRequested;
    public event Action StockNavigationRequested;
    public event Action BackRequested;

    public bool LastSetFocusResult { get; private set; }
    public string FocusDebugState { get; private set; } = "not-attempted";
    public string CurrentOwnedFocusId => GetFocusedOwnedItemId();
    public bool OwnsCurrentFocus => CurrentOwnedFocusId != null;
    public bool NativeLiveTvSelectionBound { get; private set; }

    private Layout root;
    private Layout gallery;
    private Layout cinema;
    private Layout launcher;
    private Layout galleryAppsRail;
    private Layout galleryContinueRail;
    private Layout cinemaAppsRail;
    private Layout cinemaContinueRail;
    private Layout launcherAppsRail;
    private Layout launcherContinueRail;
    private View focusOverlay;
    private View focusInnerOverlay;
    private View selectionOverlay;
    private ImageView cinemaHeroFallbackImage;
    private ImageView cinemaHeroImage;
    private TextBox cinemaHeroEyebrow;
    private TextBox cinemaHeroTitle;
    private TextBox cinemaHeroSubtitle;
    private TextBox cinemaHeroPlayMark;
    private TextBox cinemaHeroResume;
    private View cinemaHeroProgressFill;
    private string appliedCinemaHeroEyebrow;
    private string appliedCinemaHeroTitle;
    private string appliedCinemaHeroSubtitle;
    private string appliedCinemaHeroResume;
    private float? appliedCinemaHeroProgressWidth;
    private bool? appliedCinemaHeroFallbackVisible;
    private bool? appliedCinemaHeroVisible;
    private readonly List<FocusItem> galleryItems = new List<FocusItem>();
    private readonly List<FocusItem> cinemaItems = new List<FocusItem>();
    private readonly List<FocusItem> launcherItems = new List<FocusItem>();
    private readonly List<FocusItem> galleryAppItems = new List<FocusItem>();
    private readonly List<AppCard> galleryAppCards = new List<AppCard>();
    private readonly List<CachedTextLabel> galleryAppLabels =
        new List<CachedTextLabel>();
    private readonly List<FocusItem> galleryContinueItems = new List<FocusItem>();
    private readonly List<ContinueWatchingCard> galleryContinueCards =
        new List<ContinueWatchingCard>();
    private readonly List<FocusItem> cinemaAppItems = new List<FocusItem>();
    private readonly List<AppCard> cinemaAppCards = new List<AppCard>();
    private readonly List<CachedTextLabel> cinemaAppLabels =
        new List<CachedTextLabel>();
    private readonly List<FocusItem> cinemaContinueItems = new List<FocusItem>();
    private readonly List<ContinueWatchingCard> cinemaContinueCards =
        new List<ContinueWatchingCard>();
    private readonly List<FocusItem> launcherAppItems = new List<FocusItem>();
    private readonly List<AppCard> launcherAppCards = new List<AppCard>();
    private readonly List<CachedTextLabel> launcherAppLabels =
        new List<CachedTextLabel>();
    private readonly List<FocusItem> launcherContinueItems = new List<FocusItem>();
    private readonly List<ContinueWatchingCard> launcherContinueCards =
        new List<ContinueWatchingCard>();
    private readonly List<NativeActionBinding> nativeAppActionBindings =
        new List<NativeActionBinding>();
    private readonly List<NativeActionBinding> nativeContinueActionBindings =
        new List<NativeActionBinding>();
    private readonly NativeActionBinding liveTvActionBinding =
        new NativeActionBinding();
    private readonly List<FocusItem> activeItems = new List<FocusItem>();
    private readonly ContinueWatchingPresentation[] continuePresentations =
        new ContinueWatchingPresentation[ContinueWatchingCapacity];
    private View previousFocus;
    private MultiViewModel latestVm;
    private ScaffoldTheme currentTheme;
    private int heroSourceOrdinal = -1;
    private string launcherReturnAppId = "Live TV";
    private bool focusGraphInitialized;
    private bool shown;
    private bool disposed;

    private FrameRendererSurface(Layout host, MultiViewModel vm)
    {
        latestVm = vm;
        for (int i = 0; i < MaximumNativeAppCapacity; i++)
            nativeAppActionBindings.Add(new NativeActionBinding());
        for (int i = 0; i < ContinueWatchingCapacity; i++)
            nativeContinueActionBindings.Add(new NativeActionBinding());
        root = NewLayout("Frame.PageSurface.Root", 0f, 0f, 1920f, 1080f);
        ((View)root).Hide();
        ScaffoldTheme initialTheme = ReadThemeSetting();
        if (!EnsureThemeBuilt(initialTheme))
            throw new InvalidOperationException("Unable to build the selected Frame theme.");
        currentTheme = initialTheme;
        focusOverlay = FocusRing("Frame.PageSurface.FocusOverlay", 4f,
            new Color(0.965f, 0.918f, 0.859f, 1f));
        focusInnerOverlay = FocusRing("Frame.PageSurface.FocusInnerOverlay", 2f,
            new Color(0.031f, 0.043f, 0.051f, 1f));
        selectionOverlay = FocusRing("Frame.PageSurface.SelectionOverlay", 2f,
            new Color(0.780f, 0.545f, 0.337f, 1f));
        focusOverlay.Hide();
        focusInnerOverlay.Hide();
        selectionOverlay.Hide();
        ((Container)root).Add(selectionOverlay);
        ((Container)root).Add(focusOverlay);
        ((Container)root).Add(focusInnerOverlay);
        ((Container)host).Add((View)(object)root);
        SetThemeViewsVisible(gallery, galleryAppsRail, galleryContinueRail,
            initialTheme == ScaffoldTheme.Gallery);
        SetThemeViewsVisible(cinema, cinemaAppsRail, cinemaContinueRail,
            initialTheme == ScaffoldTheme.Cinema);
        SetThemeViewsVisible(launcher, launcherAppsRail, launcherContinueRail,
            initialTheme == ScaffoldTheme.Launcher);
        UpdateFocusColors();
    }

    public static FrameRendererSurface Attach(Layout host, MultiViewModel vm)
    {
        if (host == null || vm == null) return null;
        return new FrameRendererSurface(host, vm);
    }

    public void RefreshNativeContent(MultiViewModel vm)
    {
        RefreshNativeContent(vm, restoreFocus: true,
            updateSelectionOverlay: true, rebuildFocusGraph: true);
    }

    private void RefreshNativeContent(MultiViewModel vm, bool restoreFocus,
        bool updateSelectionOverlay, bool rebuildFocusGraph)
    {
        if (disposed || vm == null || !CurrentThemeIsBuilt() ||
            nativeAppActionBindings.Count != MaximumNativeAppCapacity ||
            nativeContinueActionBindings.Count != ContinueWatchingCapacity)
            return;
        latestVm = vm;

        int activeNativeAppCapacity = NativeAppCapacityFor(currentTheme);
        NativeLauncherSnapshot launcher = NativeAppTraversal.ExtractLauncher(
            vm, activeNativeAppCapacity);
        Tile liveTv = launcher.LiveTv;
        NativeLiveTvSelectionBound = liveTv != null && liveTvActionBinding.Bind(
            liveTv, NativeLeafKind.LiveTvLauncher);
        if (!NativeLiveTvSelectionBound) liveTvActionBinding.Unbind();
        NativeAppTraversal.TryReadLiveTvTitle(liveTv, out string nativeLiveTitle);
        // Live TV uses the project-owned ImageGen artwork. Samsung's native
        // presentation points at a tiny device glyph that does not suit either
        // source-owned card size.
        ActiveAppCards[0].Update(
            presentation: null, available: true,
            fallbackArtworkPath: LiveTvArtworkPath);
        string liveTitle = String.IsNullOrWhiteSpace(nativeLiveTitle)
            ? "Live TV"
            : nativeLiveTitle;
        UpdateAppLabel(ActiveAppLabels, 0, liveTitle);

        IReadOnlyList<Tile> appLeaves = launcher.Apps;
        int nextLogicalSlot = 1;
        for (int i = 0;
            i < appLeaves.Count && nextLogicalSlot < ActiveAppCards.Count;
            i++)
        {
            Tile candidate = appLeaves[i];
            NativeAppPresentation presentation = null;
            bool hasPresentation = candidate != null &&
                NativeAppTraversal.TryReadPresentation(
                    candidate, out presentation);
            if (!hasPresentation) continue;

            int bindingIndex = nextLogicalSlot - 1;
            NativeActionBinding binding = nativeAppActionBindings[bindingIndex];
            bool bound = binding.Bind(
                candidate, NativeLeafKind.WebAppLauncher);
            if (!bound)
            {
                binding.Unbind();
                continue;
            }

            ActiveAppCards[nextLogicalSlot].Update(presentation, available: true);
            SetItemAvailability(ActiveAppItems, nextLogicalSlot, available: true);
            UpdateAppLabel(
                ActiveAppLabels, nextLogicalSlot, presentation.Title);
            nextLogicalSlot++;
        }

        for (int logicalSlot = nextLogicalSlot;
            logicalSlot < ActiveAppCards.Count;
            logicalSlot++)
        {
            ActiveAppCards[logicalSlot].Update(null, available: false);
            SetItemAvailability(ActiveAppItems, logicalSlot, available: false);
            UpdateAppLabel(ActiveAppLabels, logicalSlot, String.Empty);
        }
        for (int bindingIndex = nextLogicalSlot - 1;
            bindingIndex < nativeAppActionBindings.Count;
            bindingIndex++)
        {
            nativeAppActionBindings[bindingIndex].Unbind();
        }

        IReadOnlyList<Tile> continueLeaves =
            NativeContinueWatchingTraversal.ExtractOrdered(vm);
        int activeContinueCount = ActiveContinueItems.Count;
        for (int i = 0; i < activeContinueCount; i++)
        {
            NativeActionBinding binding = nativeContinueActionBindings[i];
            Tile candidate = i < continueLeaves.Count ? continueLeaves[i] : null;
            bool bound = candidate != null && binding.Bind(
                candidate, NativeLeafKind.ContinueWatching);
            if (!bound) binding.Unbind();

            continuePresentations[i] = null;
            bool hasPresentation = candidate != null &&
                NativeContinueWatchingTraversal.TryReadPresentation(
                    candidate, out continuePresentations[i]);
            bool available = bound && hasPresentation;

            SetItemAvailability(ActiveContinueItems, i, available);
            ActiveContinueCards[i].Update(
                continuePresentations[i], available);
        }
        for (int i = activeContinueCount;
            i < nativeContinueActionBindings.Count;
            i++)
        {
            nativeContinueActionBindings[i].Unbind();
            continuePresentations[i] = null;
        }

        if (rebuildFocusGraph) RebuildActiveItems();
        int nextHero = FirstAvailableContinueOrdinal();
        if (currentTheme == ScaffoldTheme.Cinema &&
            heroSourceOrdinal >= 0 && heroSourceOrdinal < cinemaContinueItems.Count &&
            cinemaContinueItems[heroSourceOrdinal].Available)
            nextHero = heroSourceOrdinal;
        if (currentTheme == ScaffoldTheme.Cinema)
            ApplyCinemaHero(nextHero, updateSelectionOverlay);
        if (restoreFocus && shown && !ReassertCurrentFocusOverlay()) TakeFocus();
    }

    public void ApplyTheme(ScaffoldTheme theme)
    {
        if (disposed || root == null) return;
        string semanticFocus = shown ? GetFocusedOwnedItemId() : null;
        bool persist = theme != currentTheme;
        if (!PrepareTheme(theme)) return;

        SetTheme(theme, persist);
        if (shown && currentTheme == ScaffoldTheme.Cinema)
            ApplyCinemaHero(heroSourceOrdinal);
        if (shown)
        {
            bool restored = !String.IsNullOrEmpty(semanticFocus) &&
                FocusItemById(semanticFocus);
            if (!restored) TakeFocus();
        }
    }

    private bool PrepareTheme(ScaffoldTheme theme)
    {
        if (latestVm == null || !EnsureThemeBuilt(theme)) return false;

        ScaffoldTheme previousTheme = currentTheme;
        bool refreshCompleted = false;
        try
        {
            currentTheme = theme;
            // SetTheme builds the destination graph after this refresh. Keep
            // the current graph intact until that synchronous handoff.
            RefreshNativeContent(latestVm, restoreFocus: false,
                updateSelectionOverlay: false, rebuildFocusGraph: false);
            refreshCompleted = true;
        }
        finally
        {
            currentTheme = previousTheme;
            if (!refreshCompleted && theme == previousTheme && !disposed &&
                CurrentThemeIsBuilt())
                RebuildActiveItems();
        }
        return true;
    }

    private void SetTheme(ScaffoldTheme theme, bool persist)
    {
        if (disposed || root == null || !EnsureThemeBuilt(theme)) return;

        currentTheme = theme;
        SetThemeViewsVisible(gallery, galleryAppsRail, galleryContinueRail,
            theme == ScaffoldTheme.Gallery);
        SetThemeViewsVisible(cinema, cinemaAppsRail, cinemaContinueRail,
            theme == ScaffoldTheme.Cinema);
        SetThemeViewsVisible(launcher, launcherAppsRail, launcherContinueRail,
            theme == ScaffoldTheme.Launcher);
        if (theme != ScaffoldTheme.Cinema) selectionOverlay?.Hide();
        RebuildActiveItems();
        if (persist) WriteThemeSettingPreservingMetadata(theme);
        UpdateFocusColors();
        ((View)root).RaiseToTop();
        RaiseOverlaysToTop();
    }

    private bool CurrentThemeIsBuilt()
    {
        return ThemeIsBuilt(currentTheme);
    }

    private bool ThemeIsBuilt(ScaffoldTheme theme)
    {
        switch (theme)
        {
            case ScaffoldTheme.Gallery:
                return gallery != null && galleryAppsRail != null &&
                    galleryContinueRail != null && galleryItems.Count == 3 &&
                    galleryAppItems.Count == GalleryNativeAppCapacity + 1 &&
                    galleryAppCards.Count == GalleryNativeAppCapacity + 1 &&
                    galleryAppLabels.Count == GalleryNativeAppCapacity + 1 &&
                    galleryContinueItems.Count == 3 &&
                    galleryContinueCards.Count == 3;
            case ScaffoldTheme.Cinema:
                return cinema != null && cinemaAppsRail != null &&
                    cinemaContinueRail != null && cinemaItems.Count == 3 &&
                    cinemaAppItems.Count == CinemaNativeAppCapacity + 1 &&
                    cinemaAppCards.Count == CinemaNativeAppCapacity + 1 &&
                    cinemaAppLabels.Count == CinemaNativeAppCapacity + 1 &&
                    cinemaContinueItems.Count == ContinueWatchingCapacity &&
                    cinemaContinueCards.Count == ContinueWatchingCapacity;
            case ScaffoldTheme.Launcher:
                return launcher != null && launcherAppsRail != null &&
                    launcherContinueRail != null && launcherItems.Count == 3 &&
                    launcherAppItems.Count == LauncherNativeAppCapacity + 1 &&
                    launcherAppCards.Count == LauncherNativeAppCapacity + 1 &&
                    launcherAppLabels.Count == LauncherNativeAppCapacity + 1 &&
                    launcherContinueItems.Count == ContinueWatchingCapacity &&
                    launcherContinueCards.Count == ContinueWatchingCapacity;
            default:
                return false;
        }
    }

    private bool EnsureThemeBuilt(ScaffoldTheme theme)
    {
        if (disposed || root == null) return false;
        if (ThemeIsBuilt(theme)) return true;
        if (ThemeBuildStarted(theme)) return false;

        Layout scaffold;
        Layout continueRail;
        Layout appsRail;
        switch (theme)
        {
            case ScaffoldTheme.Gallery:
                scaffold = BuildGallery();
                continueRail = BuildGalleryContinueWatchingRail();
                appsRail = BuildGalleryAppsRail();
                gallery = scaffold;
                galleryContinueRail = continueRail;
                galleryAppsRail = appsRail;
                break;
            case ScaffoldTheme.Cinema:
                scaffold = BuildCinema();
                continueRail = BuildCinemaContinueWatchingRail();
                appsRail = BuildCinemaAppsRail();
                cinema = scaffold;
                cinemaContinueRail = continueRail;
                cinemaAppsRail = appsRail;
                break;
            case ScaffoldTheme.Launcher:
                scaffold = BuildLauncher();
                continueRail = BuildLauncherContinueWatchingRail();
                appsRail = BuildLauncherAppsRail();
                launcher = scaffold;
                launcherContinueRail = continueRail;
                launcherAppsRail = appsRail;
                break;
            default:
                return false;
        }

        ((View)scaffold).Hide();
        ((View)continueRail).Hide();
        ((View)appsRail).Hide();
        ((Container)root).Add((View)(object)scaffold);
        ((Container)root).Add((View)(object)continueRail);
        ((Container)root).Add((View)(object)appsRail);
        RaiseOverlaysToTop();
        return ThemeIsBuilt(theme);
    }

    private bool ThemeBuildStarted(ScaffoldTheme theme)
    {
        switch (theme)
        {
            case ScaffoldTheme.Gallery:
                return gallery != null || galleryAppsRail != null ||
                    galleryContinueRail != null || galleryItems.Count != 0 ||
                    galleryAppItems.Count != 0 || galleryAppCards.Count != 0 ||
                    galleryAppLabels.Count != 0 ||
                    galleryContinueItems.Count != 0 ||
                    galleryContinueCards.Count != 0;
            case ScaffoldTheme.Cinema:
                return cinema != null || cinemaAppsRail != null ||
                    cinemaContinueRail != null || cinemaItems.Count != 0 ||
                    cinemaAppItems.Count != 0 || cinemaAppCards.Count != 0 ||
                    cinemaAppLabels.Count != 0 ||
                    cinemaContinueItems.Count != 0 ||
                    cinemaContinueCards.Count != 0 ||
                    cinemaHeroFallbackImage != null || cinemaHeroImage != null;
            case ScaffoldTheme.Launcher:
                return launcher != null || launcherAppsRail != null ||
                    launcherContinueRail != null || launcherItems.Count != 0 ||
                    launcherAppItems.Count != 0 || launcherAppCards.Count != 0 ||
                    launcherAppLabels.Count != 0 ||
                    launcherContinueItems.Count != 0 ||
                    launcherContinueCards.Count != 0;
            default:
                return true;
        }
    }

    private static void SetThemeViewsVisible(Layout scaffold, Layout appsRail,
        Layout continueRail, bool visible)
    {
        if (scaffold != null)
        {
            if (visible) ((View)scaffold).Show();
            else ((View)scaffold).Hide();
        }
        if (appsRail != null)
        {
            if (visible) ((View)appsRail).Show();
            else ((View)appsRail).Hide();
        }
        if (continueRail != null)
        {
            if (visible) ((View)continueRail).Show();
            else ((View)continueRail).Hide();
        }
    }

    private void RaiseOverlaysToTop()
    {
        selectionOverlay?.RaiseToTop();
        focusOverlay?.RaiseToTop();
        focusInnerOverlay?.RaiseToTop();
    }

    public bool Show()
    {
        if (disposed || root == null || !CurrentThemeIsBuilt())
        {
            LastSetFocusResult = false;
            FocusDebugState = "show-unavailable";
            return false;
        }
        shown = true;
        previousFocus = FocusManager.Instance.GetCurrentFocusView();
        ((View)root).Show();
        ((View)root).RaiseToTop();
        return TakeFocus();
    }

    public bool TakeFocus()
    {
        EnsureFocusGraphInitialized();
        if (currentTheme == ScaffoldTheme.Cinema)
        {
            int ordinal = FirstAvailableContinueOrdinal();
            if (ordinal >= 0 && FocusItemById("Continue Watching " + (ordinal + 1)))
                return true;
        }
        return FocusItemById("Live TV");
    }

    public void ReleaseFocusVisuals()
    {
        if (disposed || root == null) return;
        focusOverlay?.Hide();
        focusInnerOverlay?.Hide();
    }

    public void RestoreExternalFocus()
    {
        if (disposed) return;
        RestorePreviousFocus();
    }

    public void Hide()
    {
        if (disposed || root == null) return;
        shown = false;
        focusOverlay?.Hide();
        focusInnerOverlay?.Hide();
        selectionOverlay?.Hide();
        ((View)root).Hide();
        RestorePreviousFocus();
    }

    public void Dispose()
    {
        if (disposed) return;
        disposed = true;
        shown = false;
        DetachInputHandlers(galleryItems);
        DetachInputHandlers(cinemaItems);
        DetachInputHandlers(launcherItems);
        DetachInputHandlers(galleryContinueItems);
        DetachInputHandlers(galleryAppItems);
        DetachInputHandlers(cinemaContinueItems);
        DetachInputHandlers(cinemaAppItems);
        DetachInputHandlers(launcherContinueItems);
        DetachInputHandlers(launcherAppItems);
        foreach (NativeActionBinding binding in nativeAppActionBindings)
            binding.Dispose();
        foreach (NativeActionBinding binding in nativeContinueActionBindings)
            binding.Dispose();
        liveTvActionBinding.Dispose();
        RestorePreviousFocus();
        if (root != null)
        {
            ((View)root).Unparent();
            ((BaseHandle)root).Dispose();
        }
        root = null;
        gallery = null;
        cinema = null;
        launcher = null;
        galleryAppsRail = null;
        galleryContinueRail = null;
        cinemaAppsRail = null;
        cinemaContinueRail = null;
        launcherAppsRail = null;
        launcherContinueRail = null;
        focusOverlay = null;
        focusInnerOverlay = null;
        selectionOverlay = null;
        cinemaHeroFallbackImage = null;
        cinemaHeroImage = null;
        cinemaHeroEyebrow = null;
        cinemaHeroTitle = null;
        cinemaHeroSubtitle = null;
        cinemaHeroPlayMark = null;
        cinemaHeroResume = null;
        cinemaHeroProgressFill = null;
        latestVm = null;
        NativeLiveTvSelectionBound = false;
        focusGraphInitialized = false;
        activeItems.Clear();
        galleryItems.Clear();
        cinemaItems.Clear();
        launcherItems.Clear();
        galleryContinueItems.Clear();
        galleryContinueCards.Clear();
        galleryAppItems.Clear();
        galleryAppCards.Clear();
        galleryAppLabels.Clear();
        cinemaContinueItems.Clear();
        cinemaContinueCards.Clear();
        cinemaAppItems.Clear();
        cinemaAppCards.Clear();
        cinemaAppLabels.Clear();
        launcherContinueItems.Clear();
        launcherContinueCards.Clear();
        launcherAppItems.Clear();
        launcherAppCards.Clear();
        launcherAppLabels.Clear();
        nativeAppActionBindings.Clear();
        nativeContinueActionBindings.Clear();
    }

    private Layout BuildGallery()
    {
        Layout layout = NewLayout("Frame.PageSurface.Gallery", 0f, 0f, 1920f, 1080f);

        // The stock Samsung rail occupies x=0..111. Every painted Gallery pixel
        // starts at x=112 so the rail remains visible and interactive.
        Add(layout, Plate("Gallery.Canvas", 112f, 0f, 1808f, 1080f,
            0.027f, 0.075f, 0.094f, 1f, false));
        Add(layout, ExternalImage("Gallery.Artwork", GalleryArtworkPath,
            112f, 0f, 1808f, 1080f, false));

        // NUI's static alpha bands form a deterministic bottom fade without a
        // glass panel or a placeholder card over the owner-selected artwork.
        Add(layout, Plate("Gallery.Scrim.1", 112f, 500f, 1808f, 96f,
            0.027f, 0.075f, 0.094f, 0.08f, false));
        Add(layout, Plate("Gallery.Scrim.2", 112f, 596f, 1808f, 72f,
            0.027f, 0.075f, 0.094f, 0.18f, false));
        Add(layout, Plate("Gallery.Scrim.3", 112f, 668f, 1808f, 72f,
            0.027f, 0.075f, 0.094f, 0.34f, false));
        Add(layout, Plate("Gallery.Scrim.4", 112f, 740f, 1808f, 84f,
            0.027f, 0.075f, 0.094f, 0.54f, false));
        Add(layout, Plate("Gallery.Scrim.5", 112f, 824f, 1808f, 96f,
            0.027f, 0.075f, 0.094f, 0.74f, false));
        Add(layout, Plate("Gallery.Scrim.6", 112f, 920f, 1808f, 160f,
            0.027f, 0.075f, 0.094f, 0.90f, false));

        Add(layout, Label("Blue Hour, Catskills", 168f, 58f, 620f, 50f, 30));
        Add(layout, Label("Private collection", 168f, 102f, 420f, 38f, 21,
            centered: false, secondary: true));
        Add(layout, Label("Apps", 168f, 716f, 720f, 48f, 30));
        Add(layout, Label("Continue Watching", 999f, 716f, 700f, 48f, 30));
        Add(layout, Plate("Gallery.DockDivider", 970f, 778f, 1f, 190f,
            0.70f, 0.75f, 0.75f, 0.34f, false));
        AddThemeSelector(layout, galleryItems, ScaffoldTheme.Gallery);
        return layout;
    }

    private Layout BuildCinema()
    {
        Layout layout = NewLayout("Frame.PageSurface.Cinema", 0f, 0f, 1920f, 1080f);
        Add(layout, Plate("Cinema.Canvas", 112f, 0f, 1808f, 1080f,
            0.031f, 0.043f, 0.051f, 1f, false));

        // Keep hero artwork inside a fixed 16:9 stage on the right. ShrinkToFit
        // preserves source aspect ratio and the dark canvas absorbs letterbox
        // space without stretching or cropping owner content.
        const float heroX = 760f;
        const float heroY = 0f;
        const float heroWidth = 1160f;
        const float heroHeight = 653f;
        cinemaHeroFallbackImage = DynamicImage("Cinema.HeroFallback",
            heroX, heroY, heroWidth, heroHeight);
        cinemaHeroFallbackImage.FittingMode = FittingModeType.ShrinkToFit;
        cinemaHeroFallbackImage.Hide();
        Add(layout, cinemaHeroFallbackImage);

        cinemaHeroImage = DynamicImage("Cinema.HeroArtwork",
            heroX, heroY, heroWidth, heroHeight);
        cinemaHeroImage.FittingMode = FittingModeType.ShrinkToFit;
        cinemaHeroImage.Hide();
        Add(layout, cinemaHeroImage);

        // One even wash avoids the visible seams created by stacked scrim
        // bands while still calming bright artwork behind the filmstrip.
        Add(layout, Plate("Cinema.HeroWash", heroX, heroY,
            heroWidth, heroHeight, 0.031f, 0.043f, 0.051f, 0.18f, false));

        cinemaHeroEyebrow = CinemaLabel("CONTINUE WATCHING",
            168f, 74f, 620f, 28f, 18, Bronze);
        cinemaHeroTitle = CinemaLabel("Continue Watching",
            168f, 106f, 800f, 82f, 50, Ivory);
        cinemaHeroSubtitle = CinemaLabel("Choose a title below",
            168f, 188f, 720f, 42f, 24, SecondaryIvory);
        Add(layout, cinemaHeroEyebrow);
        Add(layout, cinemaHeroTitle);
        Add(layout, cinemaHeroSubtitle);

        Add(layout, Plate("Cinema.ProgressTrack", 168f, 245f, 420f, 8f,
            0.722f, 0.690f, 0.655f, 0.28f, false));
        cinemaHeroProgressFill = Plate("Cinema.ProgressFill", 168f, 245f, 0f, 8f,
            0.780f, 0.545f, 0.337f, 1f, false);
        Add(layout, cinemaHeroProgressFill);
        cinemaHeroPlayMark = CinemaLabel("▶", 168f, 267f, 28f, 32f, 20, Bronze);
        cinemaHeroResume = CinemaLabel("Select a title to resume",
            200f, 267f, 520f, 32f, 21, Ivory);
        Add(layout, cinemaHeroPlayMark);
        Add(layout, cinemaHeroResume);
        AddThemeSelector(layout, cinemaItems, ScaffoldTheme.Cinema);
        return layout;
    }

    private Layout BuildLauncher()
    {
        Layout layout = NewLayout("Frame.PageSurface.Launcher",
            0f, 0f, 1920f, 1080f);
        Add(layout, Plate("Launcher.Canvas", 112f, 0f, 1808f, 1080f,
            0.914f, 0.929f, 0.910f, 1f, false));
        Add(layout, Plate("Launcher.HeaderAccent", 112f, 0f, 8f, 1080f,
            0.086f, 0.533f, 0.475f, 0.90f, false));

        Add(layout, CinemaLabel("DIRECT ACCESS", 168f, 42f, 360f, 24f,
            14, PaperTeal));
        Add(layout, CinemaLabel("Home", 168f, 64f, 420f, 52f,
            38, PaperInk));
        Add(layout, CinemaLabel("Your apps", 168f, 132f, 420f, 38f,
            25, PaperInk));
        Add(layout, CinemaLabel("10 slots · no scrolling",
            1480f, 136f, 368f, 30f, 15, PaperSecondary, centered: true));
        Add(layout, CinemaLabel("Continue Watching", 168f, 382f,
            520f, 38f, 25, PaperInk));
        Add(layout, CinemaLabel("Play from where you left off",
            1450f, 386f, 398f, 30f, 15, PaperSecondary, centered: true));
        AddThemeSelector(layout, launcherItems, ScaffoldTheme.Launcher);
        return layout;
    }

    private Layout BuildGalleryAppsRail()
    {
        Layout rail = NewLayout("Frame.PageSurface.GalleryAppsRail",
            0f, 0f, 1920f, 1080f);
        var liveTv = new AppCard("GalleryAppsRail.LiveTV",
            168f, 780f, 112f, 112f, 24f);
        Add(rail, (View)(object)liveTv.Root);
        galleryAppCards.Add(liveTv);
        RegisterFocusItem(galleryAppItems, (View)(object)liveTv.Root, "Live TV",
            168f, 780f, 112f, 112f, true, false, true, 0);

        for (int i = 0; i < GalleryNativeAppCapacity; i++)
        {
            int logicalSlot = i + 1;
            float x = 168f + logicalSlot * 132f;
            var card = new AppCard("GalleryAppsRail.Card." +
                (logicalSlot + 1), x, 780f, 112f, 112f, 24f);
            Add(rail, (View)(object)card.Root);
            galleryAppCards.Add(card);
            RegisterFocusItem(galleryAppItems, (View)(object)card.Root,
                "App " + (logicalSlot + 1), x, 780f, 112f, 112f,
                true, false, false, logicalSlot);
        }

        for (int i = 0; i < GalleryNativeAppCapacity + 1; i++)
        {
            float x = 168f + i * 132f;
            string initialText = i == 0 ? "Live TV" : String.Empty;
            TextBox label = Label(initialText,
                x - 16f, 907f, 144f, 42f, 20, centered: true);
            label.Name = "GalleryAppsRail.Label." + (i + 1);
            if (i > 0) label.Hide();
            galleryAppLabels.Add(new CachedTextLabel(
                label, initialText, visible: i == 0));
            Add(rail, label);
        }
        return rail;
    }

    private Layout BuildGalleryContinueWatchingRail()
    {
        Layout rail = NewLayout("Frame.PageSurface.GalleryContinueWatchingRail",
            0f, 0f, 1920f, 1080f);
        for (int i = 0; i < 3; i++)
        {
            float x = 999f + i * 284f;
            var card = new ContinueWatchingCard(
                "GalleryContinueWatching.Card." + (i + 1),
                x, 780f, 260f, 146f, 18f, cinemaStyle: false);
            Add(rail, (View)(object)card.Root);
            galleryContinueCards.Add(card);
            RegisterFocusItem(galleryContinueItems, (View)(object)card.Root,
                "Continue Watching " + (i + 1), x, 780f, 260f, 146f,
                false, true, false, i);
        }
        return rail;
    }

    private Layout BuildCinemaAppsRail()
    {
        Layout rail = NewLayout("Frame.PageSurface.CinemaAppsRail",
            0f, 0f, 1920f, 1080f);
        Add(rail, Plate("Cinema.AppShelf", 112f, 842f, 1808f, 238f,
            0.063f, 0.090f, 0.102f, 1f, false));
        Add(rail, Plate("Cinema.AppShelfDivider", 112f, 842f, 1808f, 1f,
            0.153f, 0.192f, 0.212f, 1f, false));
        Add(rail, CinemaLabel("Apps", 168f, 850f, 300f, 46f, 24, Ivory));

        var liveTv = new AppCard("CinemaAppsRail.LiveTV",
            176f, 904f, 96f, 96f, 22f);
        Add(rail, (View)(object)liveTv.Root);
        cinemaAppCards.Add(liveTv);
        RegisterFocusItem(cinemaAppItems, (View)(object)liveTv.Root, "Live TV",
            176f, 904f, 96f, 96f, true, false, true, 0);

        for (int i = 0; i < CinemaNativeAppCapacity; i++)
        {
            int logicalSlot = i + 1;
            float x = 176f + logicalSlot * 134f;
            var card = new AppCard("CinemaAppsRail.Card." + (logicalSlot + 1),
                x, 904f, 96f, 96f, 22f);
            Add(rail, (View)(object)card.Root);
            cinemaAppCards.Add(card);
            RegisterFocusItem(cinemaAppItems, (View)(object)card.Root,
                "App " + (logicalSlot + 1), x, 904f, 96f, 96f,
                true, false, false, logicalSlot);
        }

        for (int i = 0; i < CinemaNativeAppCapacity + 1; i++)
        {
            float x = 168f + i * 134f;
            string initialText = i == 0 ? "Live TV" : String.Empty;
            TextBox label = CinemaLabel(initialText,
                x, 1008f, 112f, 28f, 18, SecondaryIvory, centered: true);
            label.Name = "CinemaAppsRail.Label." + (i + 1);
            if (i > 0) label.Hide();
            cinemaAppLabels.Add(new CachedTextLabel(
                label, initialText, visible: i == 0));
            Add(rail, label);
        }
        return rail;
    }

    private Layout BuildCinemaContinueWatchingRail()
    {
        Layout rail = NewLayout("Frame.PageSurface.CinemaContinueWatchingRail",
            0f, 0f, 1920f, 1080f);
        for (int i = 0; i < ContinueWatchingCapacity; i++)
        {
            float x = 168f + i * 328f;
            var card = new ContinueWatchingCard(
                "CinemaContinueWatching.Card." + (i + 1),
                x, 590f, 304f, 171f, 14f, cinemaStyle: true);
            Add(rail, (View)(object)card.Root);
            cinemaContinueCards.Add(card);
            RegisterFocusItem(cinemaContinueItems, (View)(object)card.Root,
                "Continue Watching " + (i + 1), x, 590f, 304f, 171f,
                false, true, false, i);
        }
        return rail;
    }

    private Layout BuildLauncherAppsRail()
    {
        Layout rail = NewLayout("Frame.PageSurface.LauncherAppsRail",
            0f, 0f, 1920f, 1080f);
        const float firstX = 168f;
        const float step = 168f;
        const float y = 176f;
        const float cardWidth = 151f;
        const float cardHeight = 166f;

        var liveTv = new AppCard("LauncherAppsRail.LiveTV",
            firstX, y, cardWidth, cardHeight, 22f, launcherStyle: true);
        Add(rail, (View)(object)liveTv.Root);
        launcherAppCards.Add(liveTv);
        RegisterFocusItem(launcherAppItems, (View)(object)liveTv.Root, "Live TV",
            firstX, y, cardWidth, cardHeight, true, false, true, 0);

        for (int i = 0; i < LauncherNativeAppCapacity; i++)
        {
            int logicalSlot = i + 1;
            float x = firstX + logicalSlot * step;
            var card = new AppCard("LauncherAppsRail.Card." +
                (logicalSlot + 1), x, y, cardWidth, cardHeight, 22f,
                launcherStyle: true);
            Add(rail, (View)(object)card.Root);
            launcherAppCards.Add(card);
            RegisterFocusItem(launcherAppItems, (View)(object)card.Root,
                "App " + (logicalSlot + 1), x, y, cardWidth, cardHeight,
                true, false, false, logicalSlot);
        }

        for (int i = 0; i < LauncherNativeAppCapacity + 1; i++)
        {
            float x = firstX + i * step;
            string initialText = i == 0 ? "Live TV" : String.Empty;
            TextBox label = CinemaLabel(initialText,
                x + 6f, 296f, cardWidth - 12f, 38f, 16, PaperInk,
                centered: true);
            label.Name = "LauncherAppsRail.Label." + (i + 1);
            if (i > 0) label.Hide();
            launcherAppLabels.Add(new CachedTextLabel(
                label, initialText, visible: i == 0));
            Add(rail, label);
        }
        return rail;
    }

    private Layout BuildLauncherContinueWatchingRail()
    {
        Layout rail = NewLayout("Frame.PageSurface.LauncherContinueWatchingRail",
            0f, 0f, 1920f, 1080f);
        for (int i = 0; i < ContinueWatchingCapacity; i++)
        {
            float y = 430f + i * 113f;
            var card = new ContinueWatchingCard(
                "LauncherContinueWatching.Card." + (i + 1),
                168f, y, 1680f, 104f, 16f,
                cinemaStyle: false, launcherStyle: true);
            Add(rail, (View)(object)card.Root);
            launcherContinueCards.Add(card);
            RegisterFocusItem(launcherContinueItems, (View)(object)card.Root,
                "Continue Watching " + (i + 1), 168f, y, 1680f, 104f,
                false, true, false, i);
        }
        return rail;
    }

    private void AddFeatureCard(Layout parent, List<FocusItem> list, string title, float x, float y,
        float width, float height, float r, float g, float b, int ordinal)
    {
        View card = Plate("Card." + title.Replace(" ", string.Empty), x, y, width, height, r, g, b, 0.82f, true);
        Add(parent, card);
        Add(parent, Label(title, x + 30f, y + 26f, width - 60f, 56f, 25));
        RegisterFocusItem(list, card, title, x, y, width, height,
            false, false,
            string.Equals(title, "Live TV", StringComparison.Ordinal), ordinal);
    }

    private void AddThemeSelector(Layout parent, List<FocusItem> list,
        ScaffoldTheme selectedTheme)
    {
        const float selectorX = 850f;
        const float selectorY = 36f;
        const float buttonWidth = 108f;
        const float buttonHeight = 42f;
        const float gap = 3f;
        const float padding = 3f;
        bool light = selectedTheme == ScaffoldTheme.Launcher;

        View shell = Plate("Theme.Selector", selectorX - padding,
            selectorY - padding, buttonWidth * 3f + gap * 2f + padding * 2f,
            buttonHeight + padding * 2f,
            light ? 0.925f : 0.020f,
            light ? 0.941f : 0.047f,
            light ? 0.918f : 0.059f,
            light ? 0.90f : 0.82f, false);
        shell.CornerRadius = new Vector4(24f, 24f, 24f, 24f);
        shell.CornerRadiusPolicy = VisualTransformPolicyType.Absolute;
        Add(parent, shell);

        ScaffoldTheme[] themes =
        {
            ScaffoldTheme.Gallery,
            ScaffoldTheme.Cinema,
            ScaffoldTheme.Launcher
        };
        for (int i = 0; i < themes.Length; i++)
        {
            ScaffoldTheme option = themes[i];
            bool selected = option == selectedTheme;
            float x = selectorX + i * (buttonWidth + gap);
            View control = Plate("Theme." + option, x, selectorY,
                buttonWidth, buttonHeight,
                selected
                    ? (light ? 0.071f : 0.933f)
                    : (light ? 0.925f : 0.055f),
                selected
                    ? (light ? 0.196f : 0.953f)
                    : (light ? 0.941f : 0.075f),
                selected
                    ? (light ? 0.231f : 0.941f)
                    : (light ? 0.918f : 0.086f),
                selected ? 1f : 0.76f, true);
            control.CornerRadius = new Vector4(21f, 21f, 21f, 21f);
            control.CornerRadiusPolicy = VisualTransformPolicyType.Absolute;
            Add(parent, control);

            Color labelColor = selected
                ? (light ? new Color(0.961f, 0.969f, 0.949f, 1f) : PaperInk)
                : (light ? PaperSecondary : SecondaryIvory);
            Add(parent, CinemaLabel(option.ToString(), x + 5f,
                selectorY + 5f, buttonWidth - 10f, buttonHeight - 10f,
                15, labelColor, centered: true));
            RegisterFocusItem(list, control, ThemeId(option), x, selectorY,
                buttonWidth, buttonHeight, false, false, false, i);
        }
    }

    private static Layout NewLayout(string name, float x, float y, float width, float height)
    {
        return new Layout
        {
            Name = name,
            PositionX = x,
            PositionY = y,
            SizeWidth = width,
            SizeHeight = height,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            BackgroundColor = Color.Transparent,
            Focusable = false
        };
    }

    private static View Plate(string name, float x, float y, float width, float height,
        float r, float g, float b, float alpha, bool focusable)
    {
        return new View
        {
            Name = name,
            PositionX = x,
            PositionY = y,
            SizeWidth = width,
            SizeHeight = height,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            BackgroundColor = new Color(r, g, b, alpha),
            Focusable = focusable
        };
    }

    private static ImageView ExternalImage(string name, string path, float x, float y,
        float width, float height, bool focusable)
    {
        return new ImageView(path)
        {
            Name = name,
            PositionX = x,
            PositionY = y,
            SizeWidth = width,
            SizeHeight = height,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            BackgroundColor = Color.Transparent,
            FittingMode = FittingModeType.Fill,
            Focusable = focusable
        };
    }

    private static ImageView DynamicImage(string name, float x, float y,
        float width, float height)
    {
        return new ImageView
        {
            Name = name,
            PositionX = x,
            PositionY = y,
            SizeWidth = width,
            SizeHeight = height,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            BackgroundColor = Color.Transparent,
            FittingMode = FittingModeType.ScaleToFill,
            Focusable = false
        };
    }

    private static View FocusRing(string name, float borderWidth, Color borderColor)
    {
        return new View
        {
            Name = name,
            PositionX = 0f,
            PositionY = 0f,
            SizeWidth = 1f,
            SizeHeight = 1f,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            BackgroundColor = Color.Transparent,
            Focusable = false,
            CornerRadius = new Vector4(24f, 24f, 24f, 24f),
            CornerRadiusPolicy = VisualTransformPolicyType.Absolute,
            BorderlineWidth = borderWidth,
            BorderlineColor = borderColor,
            BorderlineOffset = 0f
        };
    }

    private static TextBox Label(string text, float x, float y, float width, float height,
        int pointSize, bool centered = false, bool secondary = false)
    {
        TextBox label = new TextBox
        {
            Name = "Label." + text.Replace(" ", string.Empty),
            Text = text,
            PointSize = pointSize,
            PositionX = x,
            PositionY = y,
            SizeWidth = width,
            SizeHeight = height,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            Focusable = false
        };
        ((Component)label).ThemeColor["TextColor"].ColorChip = "CC_Basic1100";
        if (secondary) label.Opacity = 0.74f;
        if (centered) label.HorizontalAlign = HorizontalAlignment.Center;
        label.VerticalAlign = VerticalAlignment.Center;
        return label;
    }

    private static TextBox CinemaLabel(string text, float x, float y, float width,
        float height, int pointSize, Color color, bool centered = false)
    {
        TextBox label = Label(text, x, y, width, height, pointSize, centered);
        label.TextWeight = "SamsungOne";
#pragma warning disable CS0618
        label.TextColor = color;
#pragma warning restore CS0618
        return label;
    }

    private static void Add(Layout parent, View child)
    {
        ((Container)parent).Add(child);
    }

    private static void SetTextIfChanged(
        TextBox view,
        string text,
        ref string appliedText)
    {
        if (view == null) return;
        string value = text ?? String.Empty;
        if (String.Equals(appliedText, value, StringComparison.Ordinal)) return;
        view.Text = value;
        appliedText = value;
    }

    private static void SetResourceUrl(ImageView view, string path)
    {
        if (view == null) return;
        // Native resources can be refreshed in place behind a stable local path,
        // and a prior asynchronous load may have failed. Reassign on every native
        // refresh so NUI gets another opportunity to reload the current bytes.
        view.ResourceUrl = path ?? String.Empty;
    }

    private static void SetWidthIfChanged(
        View view,
        float width,
        ref float? appliedWidth)
    {
        if (view == null || (appliedWidth.HasValue &&
            appliedWidth.Value.Equals(width)))
            return;
        view.SizeWidth = width;
        appliedWidth = width;
    }

    private static void SetVisibilityIfChanged(
        View view,
        bool visible,
        ref bool? appliedVisible)
    {
        if (view == null || (appliedVisible.HasValue &&
            appliedVisible.Value == visible))
            return;
        if (visible) view.Show();
        else view.Hide();
        appliedVisible = visible;
    }

    private void RegisterFocusItem(List<FocusItem> list, View view, string id,
        float x, float y, float width, float height, bool isApp,
        bool isContinueWatching, bool isLiveTv, int ordinal)
    {
        FocusItem item = new FocusItem(view, id, x, y, width, height,
            isApp, isContinueWatching, isLiveTv, ordinal);
        list.Add(item);
        view.Focusable = item.Available;
        view.KeyEvent += OnItemKeyEvent;
        view.FocusGained += OnItemFocusGained;
        view.FocusLost += OnItemFocusLost;
    }

    private void DetachInputHandlers(List<FocusItem> items)
    {
        foreach (FocusItem item in items)
        {
            item.View.KeyEvent -= OnItemKeyEvent;
            item.View.FocusGained -= OnItemFocusGained;
            item.View.FocusLost -= OnItemFocusLost;
        }
    }

    private void RebuildActiveItems()
    {
        focusGraphInitialized = false;
        activeItems.Clear();
        List<FocusItem> featureItems = ThemeItemsFor(currentTheme);
        activeItems.AddRange(featureItems.FindAll(item => item.Available));
        activeItems.AddRange(ActiveAppItems.FindAll(item => item.Available));
        activeItems.AddRange(ActiveContinueItems.FindAll(item => item.Available));
        ConfigureExplicitFocusGraph();
        focusGraphInitialized = true;
    }

    private void EnsureFocusGraphInitialized()
    {
        if (!focusGraphInitialized) RebuildActiveItems();
    }

    private List<FocusItem> ActiveAppItems => AppItemsFor(currentTheme);

    private List<AppCard> ActiveAppCards => AppCardsFor(currentTheme);

    private List<CachedTextLabel> ActiveAppLabels => AppLabelsFor(currentTheme);

    private List<FocusItem> ActiveContinueItems => ContinueItemsFor(currentTheme);

    private List<ContinueWatchingCard> ActiveContinueCards =>
        ContinueCardsFor(currentTheme);

    private List<FocusItem> ThemeItemsFor(ScaffoldTheme theme)
    {
        switch (theme)
        {
            case ScaffoldTheme.Gallery: return galleryItems;
            case ScaffoldTheme.Cinema: return cinemaItems;
            case ScaffoldTheme.Launcher: return launcherItems;
            default: throw new ArgumentOutOfRangeException(nameof(theme));
        }
    }

    private List<FocusItem> AppItemsFor(ScaffoldTheme theme)
    {
        switch (theme)
        {
            case ScaffoldTheme.Gallery: return galleryAppItems;
            case ScaffoldTheme.Cinema: return cinemaAppItems;
            case ScaffoldTheme.Launcher: return launcherAppItems;
            default: throw new ArgumentOutOfRangeException(nameof(theme));
        }
    }

    private List<AppCard> AppCardsFor(ScaffoldTheme theme)
    {
        switch (theme)
        {
            case ScaffoldTheme.Gallery: return galleryAppCards;
            case ScaffoldTheme.Cinema: return cinemaAppCards;
            case ScaffoldTheme.Launcher: return launcherAppCards;
            default: throw new ArgumentOutOfRangeException(nameof(theme));
        }
    }

    private List<CachedTextLabel> AppLabelsFor(ScaffoldTheme theme)
    {
        switch (theme)
        {
            case ScaffoldTheme.Gallery: return galleryAppLabels;
            case ScaffoldTheme.Cinema: return cinemaAppLabels;
            case ScaffoldTheme.Launcher: return launcherAppLabels;
            default: throw new ArgumentOutOfRangeException(nameof(theme));
        }
    }

    private List<FocusItem> ContinueItemsFor(ScaffoldTheme theme)
    {
        switch (theme)
        {
            case ScaffoldTheme.Gallery: return galleryContinueItems;
            case ScaffoldTheme.Cinema: return cinemaContinueItems;
            case ScaffoldTheme.Launcher: return launcherContinueItems;
            default: throw new ArgumentOutOfRangeException(nameof(theme));
        }
    }

    private List<ContinueWatchingCard> ContinueCardsFor(ScaffoldTheme theme)
    {
        switch (theme)
        {
            case ScaffoldTheme.Gallery: return galleryContinueCards;
            case ScaffoldTheme.Cinema: return cinemaContinueCards;
            case ScaffoldTheme.Launcher: return launcherContinueCards;
            default: throw new ArgumentOutOfRangeException(nameof(theme));
        }
    }

    private static int NativeAppCapacityFor(ScaffoldTheme theme)
    {
        switch (theme)
        {
            case ScaffoldTheme.Gallery: return GalleryNativeAppCapacity;
            case ScaffoldTheme.Cinema: return CinemaNativeAppCapacity;
            case ScaffoldTheme.Launcher: return LauncherNativeAppCapacity;
            default: return 0;
        }
    }

    private bool FocusItemAt(int index)
    {
        if (!shown || activeItems.Count == 0)
        {
            LastSetFocusResult = false;
            FocusDebugState = "focus-unavailable";
            return false;
        }
        if (index < 0) index = 0;
        if (index >= activeItems.Count) index = activeItems.Count - 1;
        FocusItem target = activeItems[index];
        bool result;
        try
        {
            result = FocusManager.Instance.SetCurrentFocusView(target.View);
        }
        catch
        {
            result = false;
        }
        LastSetFocusResult = result;
        FocusDebugState = (result ? "accepted:" : "rejected:") + target.Id;
        if (result) ShowFocusOverlay(target);
        return result;
    }

    private bool FocusItemById(string id)
    {
        int index = activeItems.FindIndex(item =>
            string.Equals(item.Id, id, StringComparison.Ordinal));
        if (index >= 0) return FocusItemAt(index);
        LastSetFocusResult = false;
        FocusDebugState = "missing:" + id;
        return false;
    }

    private string GetFocusedOwnedItemId()
    {
        try
        {
            View focused = FocusManager.Instance.GetCurrentFocusView();
            FocusItem item = activeItems.Find(candidate => SameView(candidate.View, focused));
            return item?.Id;
        }
        catch
        {
            return null;
        }
    }

    private bool ReassertCurrentFocusOverlay()
    {
        try
        {
            View focused = FocusManager.Instance.GetCurrentFocusView();
            FocusItem item = activeItems.Find(candidate =>
                SameView(candidate.View, focused));
            if (item == null) return false;
            ShowFocusOverlay(item);
            return true;
        }
        catch
        {
            return false;
        }
    }

    private void OnItemFocusGained(object sender, EventArgs args)
    {
        FocusItem item = activeItems.Find(candidate => SameView(candidate.View, sender));
        if (item != null)
        {
            if (item.IsContinueWatching)
            {
                if (currentTheme == ScaffoldTheme.Cinema)
                    ApplyCinemaHero(item.Ordinal);
            }
            ShowFocusOverlay(item);
        }
    }

    private void OnItemFocusLost(object sender, EventArgs args)
    {
        focusOverlay?.Hide();
        focusInnerOverlay?.Hide();
    }

    private void ShowFocusOverlay(FocusItem item)
    {
        if (focusOverlay == null || focusInnerOverlay == null) return;
        if (currentTheme == ScaffoldTheme.Gallery)
        {
            float galleryRadius = item.IsApp
                ? 24f
                : (item.IsContinueWatching ? 18f : 21f);
            focusOverlay.PositionX = item.X - 5f;
            focusOverlay.PositionY = item.Y - 5f;
            focusOverlay.SizeWidth = item.Width + 10f;
            focusOverlay.SizeHeight = item.Height + 10f;
            focusOverlay.CornerRadius = new Vector4(
                galleryRadius + 5f, galleryRadius + 5f,
                galleryRadius + 5f, galleryRadius + 5f);
            focusInnerOverlay.PositionX = item.X + 2f;
            focusInnerOverlay.PositionY = item.Y + 2f;
            focusInnerOverlay.SizeWidth = item.Width - 4f;
            focusInnerOverlay.SizeHeight = item.Height - 4f;
            focusInnerOverlay.CornerRadius = new Vector4(
                galleryRadius - 2f, galleryRadius - 2f,
                galleryRadius - 2f, galleryRadius - 2f);
            focusOverlay.Show();
            focusOverlay.RaiseToTop();
            focusInnerOverlay.Show();
            focusInnerOverlay.RaiseToTop();
            return;
        }
        if (currentTheme == ScaffoldTheme.Launcher)
        {
            float launcherRadius = item.IsApp
                ? 22f
                : (item.IsContinueWatching ? 16f : 21f);
            focusOverlay.PositionX = item.X - 3f;
            focusOverlay.PositionY = item.Y - 3f;
            focusOverlay.SizeWidth = item.Width + 6f;
            focusOverlay.SizeHeight = item.Height + 6f;
            focusOverlay.CornerRadius = new Vector4(
                launcherRadius + 3f, launcherRadius + 3f,
                launcherRadius + 3f, launcherRadius + 3f);
            focusInnerOverlay.PositionX = item.X + 2f;
            focusInnerOverlay.PositionY = item.Y + 2f;
            focusInnerOverlay.SizeWidth = item.Width - 4f;
            focusInnerOverlay.SizeHeight = item.Height - 4f;
            focusInnerOverlay.CornerRadius = new Vector4(
                Math.Max(0f, launcherRadius - 2f),
                Math.Max(0f, launcherRadius - 2f),
                Math.Max(0f, launcherRadius - 2f),
                Math.Max(0f, launcherRadius - 2f));
            focusOverlay.Show();
            focusOverlay.RaiseToTop();
            focusInnerOverlay.Show();
            focusInnerOverlay.RaiseToTop();
            return;
        }
        float radius = item.IsApp ? 22f : (item.IsContinueWatching ? 14f : 18f);
        focusOverlay.PositionX = item.X;
        focusOverlay.PositionY = item.Y;
        focusOverlay.SizeWidth = item.Width;
        focusOverlay.SizeHeight = item.Height;
        focusOverlay.CornerRadius = new Vector4(
            radius, radius, radius, radius);
        focusInnerOverlay.PositionX = item.X + 4f;
        focusInnerOverlay.PositionY = item.Y + 4f;
        focusInnerOverlay.SizeWidth = item.Width - 8f;
        focusInnerOverlay.SizeHeight = item.Height - 8f;
        focusInnerOverlay.CornerRadius = new Vector4(
            Math.Max(0f, radius - 4f), Math.Max(0f, radius - 4f),
            Math.Max(0f, radius - 4f), Math.Max(0f, radius - 4f));
        focusOverlay.Show();
        focusOverlay.RaiseToTop();
        focusInnerOverlay.Show();
        focusInnerOverlay.RaiseToTop();
    }

    private bool OnItemKeyEvent(object sender, View.KeyEventArgs args)
    {
        if ((int)args.Key.State > 0) return true;
        int index = activeItems.FindIndex(item => SameView(item.View, sender));
        if (index < 0) return false;

        switch (args.Key.KeyPressedName)
        {
            case "Left":
                if (!FocusLinked(activeItems[index], "Left"))
                    StockNavigationRequested?.Invoke();
                return true;
            case "Right":
                FocusLinked(activeItems[index], "Right");
                return true;
            case "Up":
                FocusLinked(activeItems[index], "Up");
                return true;
            case "Down":
                FocusItem current = activeItems[index];
                bool moved = FocusLinked(current, "Down");
                if (moved && currentTheme == ScaffoldTheme.Launcher && current.IsApp)
                {
                    launcherReturnAppId = current.Id;
                    FocusItem firstWatching = ActiveContinueItems.Find(
                        item => item.Available);
                    if (firstWatching != null)
                        firstWatching.View.UpFocusableView = current.View;
                }
                return true;
            case "Return":
            case "KP_Enter":
                FocusItem selected = activeItems[index];
                int nativeAppOrdinal = selected.Ordinal - 1;
                if (selected.IsLiveTv)
                {
                    bool selectedNatively = NativeLiveTvSelectionBound &&
                        liveTvActionBinding.Select();
                    if (!selectedNatively)
                        LiveTvRequested?.Invoke();
                }
                else if (selected.IsApp && nativeAppOrdinal >= 0 &&
                    nativeAppOrdinal < nativeAppActionBindings.Count &&
                    nativeAppActionBindings[nativeAppOrdinal].IsBound)
                {
                    nativeAppActionBindings[nativeAppOrdinal].Select();
                }
                else if (selected.IsContinueWatching && selected.Ordinal >= 0 &&
                    selected.Ordinal < nativeContinueActionBindings.Count &&
                    nativeContinueActionBindings[selected.Ordinal].IsBound)
                {
                    nativeContinueActionBindings[selected.Ordinal].Select();
                }
                else if (TryThemeFromId(selected.Id, out ScaffoldTheme selectedTheme))
                {
                    ApplyTheme(selectedTheme);
                }
                else if (string.Equals(selected.Id, "Art Mode", StringComparison.Ordinal) ||
                    string.Equals(selected.Id, "SmartThings", StringComparison.Ordinal))
                {
                    StockNavigationRequested?.Invoke();
                }
                else
                {
                    Selected?.Invoke(selected.Id);
                }
                return true;
            case "XF86Back":
                bool backHandled = BackRequested != null;
                BackRequested?.Invoke();
                return backHandled;
            default:
                return false;
        }
    }

    private bool FocusLinked(FocusItem current, string direction)
    {
        View target = direction switch
        {
            "Left" => current.View.LeftFocusableView,
            "Right" => current.View.RightFocusableView,
            "Up" => current.View.UpFocusableView,
            "Down" => current.View.DownFocusableView,
            _ => null
        };
        if (target == null) return false;
        int index = activeItems.FindIndex(item => SameView(item.View, target));
        return index >= 0 && FocusItemAt(index);
    }

    private void ConfigureExplicitFocusGraph()
    {
        foreach (FocusItem item in activeItems)
        {
            item.View.LeftFocusableView = null;
            item.View.RightFocusableView = null;
            item.View.UpFocusableView = null;
            item.View.DownFocusableView = null;
        }

        List<FocusItem> apps = ActiveAppItems.FindAll(item => item.Available);
        List<FocusItem> watching = ActiveContinueItems.FindAll(item => item.Available);
        List<FocusItem> features = ThemeItemsFor(currentTheme)
            .FindAll(item => item.Available);
        LinkHorizontal(apps);
        LinkHorizontal(features);
        if (currentTheme == ScaffoldTheme.Launcher) LinkVertical(watching);
        else LinkHorizontal(watching);

        if (features.Count > 0)
        {
            List<FocusItem> selectorTargets = new List<FocusItem>();
            if (currentTheme == ScaffoldTheme.Gallery)
            {
                selectorTargets.AddRange(apps);
                selectorTargets.AddRange(watching);
            }
            else if (currentTheme == ScaffoldTheme.Cinema)
            {
                selectorTargets.AddRange(watching.Count > 0 ? watching : apps);
            }
            else
            {
                selectorTargets.AddRange(apps.Count > 0 ? apps : watching);
            }
            LinkSelectorByCenter(features, selectorTargets);
        }

        if (currentTheme == ScaffoldTheme.Gallery)
        {
            if (apps.Count > 0 && watching.Count > 0)
            {
                apps[apps.Count - 1].View.RightFocusableView = watching[0].View;
                watching[0].View.LeftFocusableView = apps[apps.Count - 1].View;
            }
            return;
        }

        if (currentTheme == ScaffoldTheme.Cinema)
        {
            foreach (FocusItem item in watching)
            {
                FocusItem nearest = NearestByCenter(apps,
                    item.X + item.Width / 2f);
                if (nearest != null) item.View.DownFocusableView = nearest.View;
            }
            foreach (FocusItem item in apps)
            {
                FocusItem nearest = NearestByCenter(watching,
                    item.X + item.Width / 2f);
                if (nearest != null) item.View.UpFocusableView = nearest.View;
            }
            return;
        }

        if (watching.Count > 0)
        {
            foreach (FocusItem item in apps)
                item.View.DownFocusableView = watching[0].View;
            if (apps.Count > 0)
            {
                FocusItem returnTarget = apps.Find(item => String.Equals(
                    item.Id, launcherReturnAppId, StringComparison.Ordinal)) ?? apps[0];
                launcherReturnAppId = returnTarget.Id;
                watching[0].View.UpFocusableView = returnTarget.View;
            }
        }
    }

    private static void LinkHorizontal(List<FocusItem> items)
    {
        for (int i = 0; i < items.Count; i++)
        {
            items[i].View.LeftFocusableView = i > 0 ? items[i - 1].View : null;
            items[i].View.RightFocusableView = i + 1 < items.Count
                ? items[i + 1].View
                : null;
        }
    }

    private static void LinkVertical(List<FocusItem> items)
    {
        for (int i = 0; i < items.Count; i++)
        {
            items[i].View.UpFocusableView = i > 0 ? items[i - 1].View : null;
            items[i].View.DownFocusableView = i + 1 < items.Count
                ? items[i + 1].View
                : null;
        }
    }

    private static void LinkSelectorByCenter(
        List<FocusItem> selectors,
        List<FocusItem> targets)
    {
        if (selectors.Count == 0 || targets.Count == 0) return;
        foreach (FocusItem selector in selectors)
        {
            FocusItem target = NearestByCenter(targets,
                selector.X + selector.Width / 2f);
            if (target != null) selector.View.DownFocusableView = target.View;
        }
        foreach (FocusItem target in targets)
        {
            FocusItem selector = NearestByCenter(selectors,
                target.X + target.Width / 2f);
            if (selector != null) target.View.UpFocusableView = selector.View;
        }
    }

    private static FocusItem NearestByCenter(List<FocusItem> items, float centerX)
    {
        FocusItem nearest = null;
        float distance = Single.MaxValue;
        foreach (FocusItem candidate in items)
        {
            float candidateCenter = candidate.X + candidate.Width / 2f;
            float nextDistance = Math.Abs(candidateCenter - centerX);
            if (nextDistance < distance)
            {
                distance = nextDistance;
                nearest = candidate;
            }
        }
        return nearest;
    }

    private static void SetItemAvailability(
        List<FocusItem> items,
        int ordinal,
        bool available)
    {
        FocusItem item = items.Find(candidate => candidate.Ordinal == ordinal);
        if (item == null || item.Available == available) return;
        item.Available = available;
        item.View.Focusable = available;
    }

    private static void UpdateAppLabel(
        List<CachedTextLabel> labels,
        int ordinal,
        string text)
    {
        if (ordinal < 0 || ordinal >= labels.Count) return;
        labels[ordinal].Update(text);
    }

    private int FirstAvailableContinueOrdinal()
    {
        FocusItem item = ActiveContinueItems.Find(candidate => candidate.Available);
        return item?.Ordinal ?? -1;
    }

    private void UpdateFocusColors()
    {
        if (focusOverlay == null || focusInnerOverlay == null) return;
        switch (currentTheme)
        {
            case ScaffoldTheme.Cinema:
                focusOverlay.BorderlineWidth = 4f;
                focusOverlay.BorderlineColor = Ivory;
                focusInnerOverlay.BorderlineColor =
                    new Color(0.031f, 0.043f, 0.051f, 1f);
                break;
            case ScaffoldTheme.Launcher:
                focusOverlay.BorderlineWidth = 3f;
                focusOverlay.BorderlineColor = PaperBlue;
                focusInnerOverlay.BorderlineColor =
                    new Color(1f, 1f, 1f, 0.92f);
                break;
            default:
                focusOverlay.BorderlineWidth = 5f;
                focusOverlay.BorderlineColor =
                    new Color(0.373f, 0.871f, 0.910f, 1f);
                focusInnerOverlay.BorderlineColor =
                    new Color(0.027f, 0.075f, 0.094f, 0.96f);
                break;
        }
    }

    private void ApplyCinemaHero(int ordinal, bool updateSelectionOverlay = true)
    {
        if (cinemaHeroFallbackImage == null || cinemaHeroImage == null ||
            cinemaHeroTitle == null ||
            cinemaHeroSubtitle == null || cinemaHeroEyebrow == null ||
            cinemaHeroResume == null || cinemaHeroProgressFill == null)
            return;

        bool hasSource = ordinal >= 0 && ordinal < cinemaContinueItems.Count &&
            cinemaContinueItems[ordinal].Available;
        ContinueWatchingPresentation presentation = hasSource
            ? continuePresentations[ordinal]
            : null;
        heroSourceOrdinal = hasSource ? ordinal : -1;

        if (presentation == null)
        {
            SetTextIfChanged(cinemaHeroEyebrow, "CONTINUE WATCHING",
                ref appliedCinemaHeroEyebrow);
            SetTextIfChanged(cinemaHeroTitle, "Continue Watching",
                ref appliedCinemaHeroTitle);
            SetTextIfChanged(cinemaHeroSubtitle, "Choose a title below",
                ref appliedCinemaHeroSubtitle);
            SetTextIfChanged(cinemaHeroResume,
                hasSource ? "Resume selected title" : "Select a title to resume",
                ref appliedCinemaHeroResume);
            SetWidthIfChanged(cinemaHeroProgressFill, 0f,
                ref appliedCinemaHeroProgressWidth);
            UpdateCinemaHeroArtwork(null);
            if (updateSelectionOverlay)
                ShowSelectionOverlay(hasSource ? cinemaContinueItems[ordinal] : null);
            return;
        }

        string eyebrowText = String.IsNullOrWhiteSpace(presentation.AppName)
            ? "CONTINUE WATCHING"
            : "CONTINUE WATCHING  •  " + presentation.AppName.ToUpperInvariant();
        string titleText = String.IsNullOrWhiteSpace(presentation.DisplayTitle)
            ? "Continue Watching"
            : presentation.DisplayTitle;

        string context = presentation.ProgramTitle;
        if (String.Equals(context, presentation.DisplayTitle,
            StringComparison.OrdinalIgnoreCase))
            context = String.Empty;
        if (String.IsNullOrWhiteSpace(context)) context = presentation.AppName;
        string subtitleText = String.IsNullOrWhiteSpace(context)
            ? "Ready to resume"
            : context;

        string resumeText = presentation.DurationSeconds > 0
            ? "Resume · " + FormatRemaining(presentation.RemainingSeconds) + " left"
            : "Resume";
        SetTextIfChanged(cinemaHeroEyebrow, eyebrowText,
            ref appliedCinemaHeroEyebrow);
        SetTextIfChanged(cinemaHeroTitle, titleText,
            ref appliedCinemaHeroTitle);
        SetTextIfChanged(cinemaHeroSubtitle, subtitleText,
            ref appliedCinemaHeroSubtitle);
        SetTextIfChanged(cinemaHeroResume, resumeText,
            ref appliedCinemaHeroResume);
        SetWidthIfChanged(cinemaHeroProgressFill,
            420f * presentation.ProgressFraction,
            ref appliedCinemaHeroProgressWidth);

        UpdateCinemaHeroArtwork(presentation.ArtworkPath);
        if (updateSelectionOverlay)
            ShowSelectionOverlay(cinemaContinueItems[ordinal]);
    }

    private void UpdateCinemaHeroArtwork(string nativeArtworkPath)
    {
        if (cinemaHeroFallbackImage == null || cinemaHeroImage == null) return;

        if (String.IsNullOrWhiteSpace(nativeArtworkPath))
        {
            SetResourceUrl(cinemaHeroFallbackImage, GalleryArtworkPath);
            SetVisibilityIfChanged(cinemaHeroFallbackImage, true,
                ref appliedCinemaHeroFallbackVisible);
            SetResourceUrl(cinemaHeroImage, String.Empty);
            SetVisibilityIfChanged(cinemaHeroImage, false,
                ref appliedCinemaHeroVisible);
        }
        else
        {
            SetResourceUrl(cinemaHeroImage, nativeArtworkPath);
            SetVisibilityIfChanged(cinemaHeroImage, true,
                ref appliedCinemaHeroVisible);
            SetResourceUrl(cinemaHeroFallbackImage, String.Empty);
            SetVisibilityIfChanged(cinemaHeroFallbackImage, false,
                ref appliedCinemaHeroFallbackVisible);
        }
    }

    private static string FormatRemaining(int seconds)
    {
        int minutes = Math.Max(0, (seconds + 59) / 60);
        if (minutes < 60) return minutes + " min";
        int hours = minutes / 60;
        int trailingMinutes = minutes % 60;
        return trailingMinutes == 0
            ? hours + " hr"
            : hours + " hr " + trailingMinutes + " min";
    }

    private void ShowSelectionOverlay(FocusItem item)
    {
        if (selectionOverlay == null || currentTheme != ScaffoldTheme.Cinema ||
            item == null || !item.IsContinueWatching)
        {
            selectionOverlay?.Hide();
            return;
        }
        selectionOverlay.PositionX = item.X - 6f;
        selectionOverlay.PositionY = item.Y - 6f;
        selectionOverlay.SizeWidth = item.Width + 12f;
        selectionOverlay.SizeHeight = item.Height + 12f;
        selectionOverlay.CornerRadius = new Vector4(20f, 20f, 20f, 20f);
        selectionOverlay.Show();
        selectionOverlay.RaiseToTop();
    }

    private static bool SameView(View expected, object candidate)
    {
        View actual = candidate as View;
        return expected != null && actual != null &&
            (BaseHandle)expected == (BaseHandle)actual;
    }

    private static string ThemeId(ScaffoldTheme theme) =>
        ThemeControlId + " " + theme;

    private static bool TryThemeFromId(string id, out ScaffoldTheme theme)
    {
        if (String.Equals(id, ThemeId(ScaffoldTheme.Gallery),
            StringComparison.Ordinal))
        {
            theme = ScaffoldTheme.Gallery;
            return true;
        }
        if (String.Equals(id, ThemeId(ScaffoldTheme.Cinema),
            StringComparison.Ordinal))
        {
            theme = ScaffoldTheme.Cinema;
            return true;
        }
        if (String.Equals(id, ThemeId(ScaffoldTheme.Launcher),
            StringComparison.Ordinal))
        {
            theme = ScaffoldTheme.Launcher;
            return true;
        }
        theme = DefaultTheme;
        return false;
    }

    private static ScaffoldTheme ReadThemeSetting()
    {
        try
        {
            FileInfo setting = new FileInfo(ThemeSettingPath);
            if (!setting.Exists || setting.Length <= 0 || setting.Length > 128)
                return DefaultTheme;

            string value = File.ReadAllText(ThemeSettingPath, Encoding.UTF8).Trim();
            if (string.Equals(value, "cinema", StringComparison.OrdinalIgnoreCase))
                return ScaffoldTheme.Cinema;
            if (string.Equals(value, "gallery", StringComparison.OrdinalIgnoreCase))
                return ScaffoldTheme.Gallery;
            if (string.Equals(value, "launcher", StringComparison.OrdinalIgnoreCase))
                return ScaffoldTheme.Launcher;
        }
        catch
        {
        }
        return DefaultTheme;
    }

    private static bool WriteThemeSettingPreservingMetadata(ScaffoldTheme theme)
    {
        try
        {
            FileInfo setting = new FileInfo(ThemeSettingPath);
            if (!setting.Exists || setting.Length <= 0 || setting.Length > 128)
                return false;

            string value;
            switch (theme)
            {
                case ScaffoldTheme.Gallery: value = "gallery\n"; break;
                case ScaffoldTheme.Cinema: value = "cinema\n"; break;
                case ScaffoldTheme.Launcher: value = "launcher\n"; break;
                default: return false;
            }
            byte[] bytes = Encoding.UTF8.GetBytes(value);
            using (FileStream stream = new FileStream(
                ThemeSettingPath, FileMode.Open, FileAccess.Write, FileShare.None))
            {
                // The installer deliberately publishes this file with a fixed
                // owner, group, mode, and Smack label. Replacing its inode would
                // discard that metadata and make the managed state recoverable.
                // Truncating the existing regular file keeps the attested inode.
                stream.SetLength(0);
                stream.Write(bytes, 0, bytes.Length);
                stream.Flush(flushToDisk: true);
            }
            return true;
        }
        catch
        {
            return false;
        }
    }

    private void RestorePreviousFocus()
    {
        if (previousFocus == null) return;
        try
        {
            FocusManager.Instance.SetCurrentFocusView(previousFocus);
        }
        catch
        {
        }
        previousFocus = null;
    }
}
}
